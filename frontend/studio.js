/* NitoWorkspace: front end only.
   Preview first, pay when you generate: every message builds a free preview, and a part's full
   files (STEP, IGES, DXF, PDF) unlock when the person presses Generate, which spends credits.
   The price depends on the AI tier that planned the version, and there is no daily message limit.
   All backend calls go through the `Backend` object near the top. When the chat backend
   changes, replace `Backend.send` and leave the rest alone.
   Add ?demo=1 to the URL to explore the interface with sample parts and no sign-in. */
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { STLLoader } from "three/addons/loaders/STLLoader.js";
import { analyzeMesh, describeFace, describePair, fmtLen, splitIslands } from "./mesh-measure.js";
import { applyRealisticLook, prepareStlGeometry, buildPartObject, materialFor, finishFor, setWireframe, disposeObject } from "./viewer-look.js";
import * as Home from "./home.js";
import * as Inspector from "./inspector.js";
import * as Panel from "./assembly-panel.js";
import * as Modes from "./modes.js";

const Auth = window.NitoAuth;
const BASE = Auth.API_BASE;
const DEMO = new URLSearchParams(location.search).get("demo") === "1";
const $ = (id) => document.getElementById(id);
const esc = (v) => { const d = document.createElement("div"); d.textContent = v == null ? "" : String(v); return d.innerHTML; };
const uid = () => Math.random().toString(36).slice(2, 10);
const IS_TOUCH = matchMedia("(hover: none)").matches;

/* ============================================================ backend adapter */
const Backend = {
  /* One chat turn. The server reads the whole conversation and the current part's spec
     (POST /chats/{id}/messages), decides build, edit or answer, charges, builds and stores
     everything. Returns { reply, part?, needCredits?, balance?, authExpired?, error? }. */
  async send({ chat, text }) {
    if (DEMO) return Demo.send(text, lastPart(chat));
    const body = { content: text, ...(S.model ? { model: S.model } : {}) };
    /* /turns saves the turn as a background job: a quick answer comes straight back, a long one is followed to the end and
       survives closing the page. A server without it (404 "Not Found") gets the old /messages request. */
    let r = S.background === false ? null : await api("POST", `/chats/${chat.id}/turns`, body);
    if (!r || (r.status === 404 && r.data && r.data.detail === "Not Found")) { S.background = false; r = await api("POST", `/chats/${chat.id}/messages`, body); }
    if (!r.ok && r.status === 422) r = await api("POST", `/chats/${chat.id}/messages`, { content: text });   // an older server that does not take "model"
    if (r.authExpired) return { authExpired: true };
    const job = r.data && r.data.job;
    if (job && (r.status === 202 || r.status === 409 || r.ok) && (job.status === "queued" || job.status === "running")) return await followJob(chat, job);
    if (job && job.status === "failed") return { reply: job.error || "The build failed. Nothing was charged.", error: true, status: 0 };
    if (job && job.status === "cancelled") return { reply: job.error || "Cancelled.", error: false };
    if (!r.ok) {
      const msg = r.status === 409 ? "I am still working on your last message. Give me a moment."
        : r.status === 404 ? "I could not find this chat any more. Start a new design."
        : (r.detail || "Something went wrong building that. Please try again.") + (r.status ? ` [${r.status}]` : "");
      return { reply: msg, error: true, status: r.status };
    }
    return turnOut(r.data);
  },

  async exportFile(part, fmt) {
    if (DEMO) { await sleep(700); toast("Demo mode: no file is produced."); return; }
    const session = Auth.getSession();
    if (!session) throw new Error("Your session expired. Sign in again.");
    if (fmt === "stl") {
      const blob = await fetchStl(part, true);
      return blobDownload(blob, (part.title || "part").replace(/\s+/g, "_") + ".stl");
    }
    if (fmt.startsWith("pcb:")) {
      const kind = fmt.slice(4);
      const pr = await fetch(`${BASE}/pcb/jobs/${part.jobId}/link`, { method: "POST", headers: { Authorization: "Bearer " + session.session_id, "Content-Type": "application/json" }, body: JSON.stringify({ kind }) });
      if (!pr.ok) { const e = await pr.json().catch(() => ({})); throw new Error(e.detail || "Download failed (HTTP " + pr.status + ").") }
      const pinfo = await pr.json();
      return deliver(BASE + pinfo.url, pinfo.filename || `${part.jobId}-${kind}`);
    }
    const r = await fetch(`${BASE}/export/${fmt}/${part.jobId}/link`, { method: "POST", headers: { Authorization: "Bearer " + session.session_id } });
    if (!r.ok) { const e = await r.json().catch(() => ({})); throw new Error(e.detail || "Export failed (HTTP " + r.status + ").") }
    const info = await r.json();
    deliver(BASE + info.url, info.filename || `${part.jobId}.${fmt}`);
  },

  /* The template picker's cards. */
  async templates() {
    if (DEMO) return DEMO_TEMPLATES;
    const r = await api("GET", "/templates");
    return r.ok ? r.data : null;
  },

  /* Start a part from a template: a free preview, no AI. Same reply shape as send(). */
  async applyTemplate({ chat, id, text }) {
    if (DEMO) return Demo.send(text, lastPart(chat));
    const r = await api("POST", `/chats/${chat.id}/templates/${id}`);
    if (r.authExpired) return { authExpired: true };
    if (!r.ok) return { reply: r.detail || "I could not start that template. Please try again.", error: true };
    const d = r.data;
    return { reply: d.assistant_message.content, part: d.part ? fromServerPart(d.part) : null, balance: d.balance,
      choices: (d.assistant_message.meta && d.assistant_message.meta.choices) || [],
      requirements: d.requirements || [], newRequirements: d.new_requirements || [] };
  },

  /* Open an attached file the server kept (a STEP, a DXF, a traced picture...) as an editable part. Free preview, no AI.
     Same reply shape as send(). */
  async startImport({ chat, importId }) {
    if (DEMO) return { reply: "Sign in to edit files.", error: true };
    const r = await api("POST", `/chats/${chat.id}/imports/${importId}/part`);
    if (r.authExpired) return { authExpired: true };
    if (!r.ok) return { reply: r.detail || "I could not open that file as a part. Please try again.", error: true, status: r.status };
    const d = r.data;
    return { reply: d.assistant_message.content, part: d.part ? fromServerPart(d.part) : null, balance: d.balance, choices: [],
      requirements: d.requirements || [], newRequirements: d.new_requirements || [] };
  },

  /* Manufacturability check for one process: paid once per version and process, then reopened free. */
  async check(chat, part, process) {
    if (DEMO) { await sleep(800); return { ok: true, charged: 5, balance: S.balance == null ? 19 : S.balance - 5, report: demoReport(process) }; }
    const r = await api("POST", `/chats/${chat.id}/parts/${part.id}/check`, { process });
    if (r.authExpired) return { authExpired: true };
    if (r.status === 402) return { needCredits: true, detail: r.detail };
    if (!r.ok) return { error: r.detail || "I could not run the check. Please try again." };
    return { ok: true, report: r.data.report, charged: r.data.charged, balance: r.data.balance };
  },

  /* Pay for this version and unlock its full files. Safe to repeat: a version that is
     already paid costs nothing. Returns { ok, balance } or { needCredits } or { authExpired }. */
  async generate(chat, part) {
    if (DEMO) { await sleep(900); return { ok: true, charged: 1, balance: S.balance == null ? 23 : S.balance - 1 }; }
    const r = await api("POST", `/chats/${chat.id}/parts/${part.id}/generate`);
    if (r.authExpired) return { authExpired: true };
    if (r.status === 402) return { needCredits: true, detail: r.detail };
    if (!r.ok) return { error: r.detail || "I could not build the files. Please try again." };
    return { ok: true, balance: r.data.balance, charged: r.data.charged };
  },

  async meter() {
    if (DEMO) return { plan: "pro", used_pct: 24, resets_at: null, standard_open: true };
    const r = await api("GET", "/billing/usage");
    return r.ok ? r.data : null;
  }
};

/* The send button is only unavailable while a message is being worked on. An empty box never greys it out. */
function syncSend() { const b = $("send"); if (b) b.disabled = !!S.busy; }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function flatParams(p) {
  const out = {};
  Object.entries(p.parameters || {}).forEach(([k, v]) => { if (k !== "operations" && typeof v !== "object") out[k] = v; });
  return out;
}
function collectNotes(data) {
  const v = data.validation || {}, ws = (v.warnings || []).map(String), notes = [...new Set(ws)];
  const nums = (s) => (String(s).match(/-?\d+(?:\.\d+)?/g) || []).map(Number);
  const has = (n, x) => n.some((y) => Math.abs(y - Number(x)) < 1e-6);
  // a warning that already states the old and new value covers its correction, so say it once
  Object.entries(v.corrections || {}).forEach(([k, c]) => { if (!ws.some((w) => { const n = nums(w); return has(n, c.old) && has(n, c.new); })) notes.push(`${k}: ${c.old} to ${c.new}`); });
  return notes;
}
function titleFor(t) { return String(t || "part").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()); }
function replyFor(part, isEdit) {
  const n = Object.keys(part.params).length;
  let s = isEdit ? `Updated. This is a new free preview of the ${part.title} with your change applied.` : `Here is a free preview of your ${part.title}, built as a solid with ${n} parameter${n === 1 ? "" : "s"}.`;
  if (part.notes && part.notes.length) {
    const kept = part.notes.filter((n) => String(n).includes("Kept as you typed")).length;
    s += kept === part.notes.length ? `\n\nI kept the sizes you typed and flagged a few that may cause problems. The details are under Specs.`
      : kept ? `\n\nI adjusted some values and flagged others you typed. The details are under Specs.`
      : `\n\nI adjusted a few values to keep it manufacturable. The details are under Specs.`;
  }
  s += `\n\nTell me what to change, as often as you like. When it looks right, press Generate for the STEP, IGES, DXF, PDF, GLB and 3MF files.`;
  return s;
}

/* ============================================================ server api */
async function api(method, path, body, ms) {
  const s = Auth.getSession();
  if (!s) return { authExpired: true };
  let res;
  const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), ms || 170000);
  try {
    res = await fetch(BASE + path, {
      method, body: body ? JSON.stringify(body) : undefined, signal: ctl.signal,
      headers: { Authorization: "Bearer " + s.session_id, ...(body ? { "Content-Type": "application/json" } : {}) }
    });
  } catch (e) {
    clearTimeout(timer);
    return { ok: false, status: 0, detail: e && e.name === "AbortError"
      ? "This is taking much longer than usual, so I stopped waiting. The build may still be running. Open this chat again in a minute, or try a simpler version of the part."
      : "I could not reach the server. Check your connection and try again." };
  }
  clearTimeout(timer);
  if (res.status === 401) return { authExpired: true };
  let data = null; try { data = await res.json(); } catch (e) { /* empty body */ }
  const d = data && (data.detail || data.error || data.message);
  let detail = errText(d);
  if (!res.ok) {
    console.warn("NitoCAD API", method, path, res.status, data);
    if (!detail) detail = `The server answered ${res.status}. Please try again.`;
  }
  return { ok: res.ok, status: res.status, data, detail };
}
/* A readable line from whatever the server put in "detail": text, a list of validation errors, or an object. */
function errText(d) {
  if (!d) return "";
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map((e) => (e && e.msg) ? ((e.loc || []).filter((x) => x !== "body").join(".") + (e.loc && e.loc.length > 1 ? ": " : "") + e.msg) : String(e)).join("; ").slice(0, 240);
  if (typeof d === "object") return String(d.message || d.error || d.detail || JSON.stringify(d)).slice(0, 240);
  return String(d);
}
function fromServerPart(p) {
  const spec = p.spec || {};
  return {
    id: p.id, version: p.version, jobId: p.job_id, title: p.title, partType: p.part_type, paid: p.paid !== false, checks: p.checks || {}, generateCredits: p.generate_credits || 10, aiTier: p.ai_tier || "basic",
    params: flatParams({ parameters: spec.parameters || {} }), material: spec.material || "", notes: p.notes || [],
    description: "", spec,
    facts: p.facts || {}, reqResults: p.requirement_results || []
  };
}
function fromServerChat(c) {
  const parts = {};
  (c.parts || []).forEach((p) => { parts[p.id] = fromServerPart(p); });
  return {
    id: c.id, title: c.title, updatedAt: Date.parse(c.updated_at) || Date.now(), remote: true, loaded: true, parts, requirements: c.requirements || [],
    messages: (c.messages || []).map((m) => ({ id: m.id, role: m.role, text: m.content, partId: m.part_id || undefined, needCredits: !!(m.meta && m.meta.needs_credits), choices: (m.meta && m.meta.choices) || [], diff: (m.meta && m.meta.diff) || null }))
  };
}

/* ============================================================ demo backend */
const Demo = {
  async send(text, lastPart) {
    await sleep(1800);
    const t = (lastPart ? lastPart.description + " " : "") + text;
    const low = t.toLowerCase();
    const kind = /gear/.test(low) ? "gear" : /shaft|coupling|rod/.test(low) ? "shaft" : /box|enclosure|case/.test(low) ? "box" : "bracket";
    const num = (re, d) => { const m = low.match(re); return m ? parseFloat(m[1]) : d; };
    const thick = /thicker/.test(low) && lastPart ? Math.round(lastPart.params.thickness_mm * 1.2 * 10) / 10 : num(/(\d+(?:\.\d+)?)\s*mm thick/, 3);
    const defs = {
      bracket: { width_mm: num(/(\d+)\s*mm wide/, 50), height_mm: num(/(\d+)\s*mm tall/, 60), thickness_mm: thick, holes: num(/(\d+)\s*holes/, 4), fillet_mm: 5 },
      gear: { teeth: num(/(\d+)\s*teeth/, 20), module: num(/module\s*(\d+(?:\.\d+)?)/, 2), thickness_mm: num(/(\d+)\s*mm thick/, 10), bore_mm: num(/(\d+)\s*mm bore/, 5) },
      shaft: { diameter_mm: num(/(\d+)\s*mm diameter/, 10), length_mm: num(/(\d+)\s*mm long/, 50), chamfer_mm: 0.5 },
      box: { length_mm: 100, width_mm: 80, height_mm: 50, wall_mm: 3, lid: true }
    };
    const part = {
      id: uid(), description: t, jobId: "demo-" + uid(), demoKind: kind, partType: kind === "bracket" ? "l_bracket" : kind,
      params: defs[kind], material: "6061 aluminum", notes: [], createdAt: Date.now(), paid: false
    };
    part.title = titleFor(part.partType);
    return { reply: replyFor(part, !!lastPart), part };
  },
  geometry(kind, p) {
    const g = new THREE.Group();
    const mat = materialFor("aluminum");
    const add = (geo, x = 0, y = 0, z = 0) => { const m = new THREE.Mesh(geo, mat); m.position.set(x, y, z); g.add(m); return m; };
    if (kind === "gear") {
      const N = Math.max(6, Math.round(p.teeth || 20)), ro = (p.module || 2) * N / 2 + (p.module || 2), ri = ro - (p.module || 2) * 2.2;
      const sh = new THREE.Shape();
      for (let i = 0; i < N; i++) {
        const a = (i / N) * Math.PI * 2, w = Math.PI / N;
        const pts = [[ri, a], [ri, a + w * 0.3], [ro, a + w * 0.55], [ro, a + w * 0.95], [ri, a + w * 1.2]];
        pts.forEach(([r, ang], j) => { const x = Math.cos(ang) * r, y = Math.sin(ang) * r; (i === 0 && j === 0) ? sh.moveTo(x, y) : sh.lineTo(x, y); });
      }
      const hole = new THREE.Path(); hole.absarc(0, 0, (p.bore_mm || 5) / 2, 0, Math.PI * 2, true); sh.holes.push(hole);
      const geo = new THREE.ExtrudeGeometry(sh, { depth: p.thickness_mm || 10, bevelEnabled: false });
      geo.rotateX(-Math.PI / 2); add(geo);
    } else if (kind === "shaft") {
      const r = (p.diameter_mm || 10) / 2, L = p.length_mm || 50, c = p.chamfer_mm || 0.5;
      const geo = new THREE.LatheGeometry([[0, 0], [r - c, 0], [r, c], [r, L - c], [r - c, L], [0, L]].map(([x, y]) => new THREE.Vector2(x, y)), 48);
      geo.rotateZ(Math.PI / 2); add(geo);
    } else if (kind === "box") {
      const L = p.length_mm, W = p.width_mm, H = p.height_mm, t = p.wall_mm;
      add(new THREE.BoxGeometry(L, t, W), 0, t / 2, 0);
      add(new THREE.BoxGeometry(L, H, t), 0, H / 2, W / 2 - t / 2);
      add(new THREE.BoxGeometry(L, H, t), 0, H / 2, -W / 2 + t / 2);
      add(new THREE.BoxGeometry(t, H, W - 2 * t), L / 2 - t / 2, H / 2, 0);
      add(new THREE.BoxGeometry(t, H, W - 2 * t), -L / 2 + t / 2, H / 2, 0);
    } else {
      const w = p.width_mm || 50, h = p.height_mm || 60, t = p.thickness_mm || 3, d = 40;
      const base = new THREE.Shape(); base.moveTo(0, 0); base.lineTo(w, 0); base.lineTo(w, d); base.lineTo(0, d); base.closePath();
      const n = Math.min(6, Math.max(0, Math.round(p.holes || 4)));
      for (let i = 0; i < n; i++) { const hp = new THREE.Path(); hp.absarc(w * (0.2 + 0.6 * (i % 2)), d * (0.28 + 0.44 * Math.floor(i / 2) / Math.max(1, Math.ceil(n / 2) - 1 || 1)), 2.6, 0, Math.PI * 2, true); base.holes.push(hp); }
      const g1 = new THREE.ExtrudeGeometry(base, { depth: t, bevelEnabled: false }); g1.rotateX(-Math.PI / 2); g1.translate(-w / 2, 0, d / 2);
      add(g1);
      add(new THREE.BoxGeometry(w, h, t), 0, h / 2, -d / 2 + t / 2);
    }
    const b = new THREE.Box3().setFromObject(g), c = b.getCenter(new THREE.Vector3());
    g.children.forEach((m) => { m.position.sub(new THREE.Vector3(c.x, 0, c.z)); });
    return g;
  }
};

/* ============================================================ state + storage */
const S = { chats: [], activeId: null, activePartId: null, busy: false, balance: null, tab: "specs" };
let storeKey = "nitocad_studio_v1:guest";
function userKey() { const s = Auth.getSession(); return DEMO ? "demo" : (s ? (s.email || s.wallet_address || "user") : "guest"); }
async function load() {
  S.activeId = null;
  storeKey = "nitocad_studio_v1:" + userKey();
  if (DEMO) {
    try { S.chats = JSON.parse(localStorage.getItem(storeKey) || "[]"); } catch (e) { S.chats = []; }
    S.chats.sort((a, b) => b.updatedAt - a.updatedAt);
    return;
  }
  await migrateLocal();
  const r = await api("GET", "/chats");
  if (r.authExpired) { Auth.clearSession(); return; }
  S.chats = r.ok ? r.data.chats.map((c) => ({
    id: c.id, title: c.title, updatedAt: Date.parse(c.updated_at) || Date.now(), remote: true, loaded: false,
    count: c.message_count, messages: [], parts: {}
  })) : [];
  if (!r.ok) toast(r.detail || "Could not load your chats.");
}
/* Chats saved in this browser before server storage existed are uploaded once, then set aside. */
async function migrateLocal() {
  let raw = null;
  try { raw = localStorage.getItem(storeKey); } catch (e) { return; }
  if (!raw) return;
  let chats = [];
  try { chats = JSON.parse(raw); } catch (e) { return; }
  chats = (chats || []).filter((c) => c && c.messages && c.messages.length).slice(0, 50);
  if (!chats.length) { try { localStorage.removeItem(storeKey); } catch (e) { /* ignore */ } return; }
  const r = await api("POST", "/chats/import", { chats });
  if (r.ok) {
    try { localStorage.setItem(storeKey + ":imported", raw); localStorage.removeItem(storeKey); } catch (e) { /* ignore */ }
    toast(`Moved ${r.data.imported} chat${r.data.imported === 1 ? "" : "s"} to your account.`);
  }
}
async function loadChat(c) {
  if (DEMO || c.loaded || !c.remote) return true;
  const r = await api("GET", `/chats/${c.id}`);
  if (r.authExpired) { Auth.clearSession(); return false; }
  if (!r.ok) { toast(r.detail || "Could not open that chat."); return false; }
  Object.assign(c, fromServerChat(r.data));
  c.activeJob = r.data.active_job || null;
  if (c.activeJob) setTimeout(() => { if (S.activeId === c.id && c.activeJob && !S.busy) resumeJob(c, c.activeJob); }, 400);
  return true;
}
let saveT = 0;
function save() {   /* demo mode only: real accounts are stored on the server */
  if (!DEMO) return;
  clearTimeout(saveT);
  saveT = setTimeout(() => { try { localStorage.setItem(storeKey, JSON.stringify(S.chats.slice(0, 60))); } catch (e) { /* ignore */ } }, 150);
}
const chat = () => S.chats.find((c) => c.id === S.activeId) || null;
function newChat() { const c = { id: uid(), title: "New design", createdAt: Date.now(), updatedAt: Date.now(), messages: [], parts: {}, remote: false, loaded: true }; S.chats.unshift(c); return c; }
function partOf(c, id) { return c && c.parts[id]; }
function lastPart(c) { if (!c) return null; for (let i = c.messages.length - 1; i >= 0; i--) { const m = c.messages[i]; if (m.partId && c.parts[m.partId]) return c.parts[m.partId]; } return null; }
function versionsOf(c, part) { const all = []; c.messages.forEach((m) => { if (m.partId && c.parts[m.partId]) all.push(c.parts[m.partId]); }); return all; }

/* ============================================================ toast + downloads */
let toastT;
function toast(msg) { const t = $("toast"); t.textContent = msg; t.classList.add("on"); clearTimeout(toastT); toastT = setTimeout(() => t.classList.remove("on"), 3200); }
const IS_MOBILE = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
function deliver(url, filename) {
  const a = document.createElement("a"); a.href = url; a.rel = "noopener"; a.style.display = "none";
  document.body.appendChild(a); a.click(); setTimeout(() => a.remove(), 1000);
  if (IS_MOBILE) saveBar(url, filename);
}
function saveBar(url, filename) {
  const old = $("saveBar"); if (old) old.remove();
  const bar = document.createElement("div"); bar.id = "saveBar";
  bar.style.cssText = "position:fixed;left:12px;right:12px;bottom:calc(12px + env(safe-area-inset-bottom,0px));z-index:200;background:#1C1C1C;color:#fff;border-radius:14px;padding:12px 14px;display:flex;gap:10px;align-items:center;font-size:.85rem;";
  bar.innerHTML = `<span style="flex:1;min-width:0;word-break:break-all">Download started. Not saving? ${esc(filename)}</span>`;
  const a = document.createElement("a"); a.href = url; a.textContent = "Tap to save"; a.setAttribute("download", filename);
  a.style.cssText = "background:#13A57D;color:#fff;padding:9px 14px;border-radius:999px;font-weight:600;text-decoration:none;white-space:nowrap";
  const x = document.createElement("button"); x.textContent = "\u2715"; x.setAttribute("aria-label", "Dismiss"); x.style.cssText = "background:none;border:0;color:#A6A6A6;font-size:18px";
  x.onclick = () => bar.remove(); a.onclick = () => setTimeout(() => bar.remove(), 1500);
  bar.append(a, x); document.body.appendChild(bar); setTimeout(() => bar.remove(), 25000);
}
async function blobDownload(blob, filename) {
  if (IS_MOBILE && navigator.canShare && navigator.share) {
    try { const f = new File([blob], filename, { type: blob.type || "application/octet-stream" }); if (navigator.canShare({ files: [f] })) { await navigator.share({ files: [f], title: filename }); return; } }
    catch (e) { if (e && e.name === "AbortError") return; }
  }
  const url = URL.createObjectURL(blob);
  if (IS_MOBILE) { saveBar(url, filename); return; }
  const a = document.createElement("a"); a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}
async function fetchStl(part, asBlob) {
  if (isCodegen(part)) { const buf = await codegenStl(part); return asBlob ? new Blob([buf], { type: "model/stl" }) : buf; }
  const url = `${BASE}/download/job/${part.jobId}/stl`;
  const r = await fetch(url, { headers: Auth.authHeader() });
  if (!r.ok) throw new Error("Could not load the mesh (HTTP " + r.status + ").");
  return asBlob ? r.blob() : r.arrayBuffer();
}

/* ============================================================ viewer */
const V = { ready: false, running: false, mesh: null, wire: false, grid: true, token: 0 };
/* ---- Which way is up. CAD files (STEP, most STL) have Z up and the viewer turns them with rotateX(-90deg), so
   CAD X is the viewer's +X, CAD Y is its -Z and CAD Z is its +Y. A file made with Y up skips that turn.
   The Up button switches between the two and the choice is remembered in this browser. ---- */
/* UP.pref is the choice for designs (kept in this browser). UP.axis is what the main viewer shows right now: it equals
   UP.pref for a design, and is the file's own choice for a file attached from the computer. Live chat cards always use UP.pref. */
const UP = { axis: "z", pref: "z" };
try { const u = localStorage.getItem("nitocad.up"); if (u === "y" || u === "z") UP.axis = UP.pref = u; } catch (_) { /* storage can be blocked */ }
const upLabel = (up = UP.axis) => up === "z" ? "Z up" : "Y up";
function upTurn(obj, up = UP.axis) { obj.rotation.x = up === "y" ? Math.PI / 2 : 0; return obj; }   // undoes the CAD turn already in the geometry
const axisNames = (up = UP.axis) => up === "z" ? ["X", "Z", "Y"] : ["X", "Y", "Z"];               // names of the viewer's x, y and z
function axesFor(up = UP.axis) {
  const y = up === "z" ? [0, 0, -1] : [0, 1, 0], z = up === "z" ? [0, 1, 0] : [0, 0, 1];
  return [{ name: "X", dir: [1, 0, 0], color: 0xE5484D }, { name: "Y", dir: y, color: 0x30A46C }, { name: "Z", dir: z, color: 0x3E63DD }];
}
function dimText(size, up = UP.axis) {
  const n = axisNames(up), v = { [n[0]]: size.x, [n[1]]: size.y, [n[2]]: size.z };
  const big = Math.max(size.x, size.y, size.z) >= 3000, f = (k) => big ? (k / 1000).toFixed(2) : k.toFixed(1);   /* civil parts read better in metres */
  return `X ${f(v.X)} x Y ${f(v.Y)} x Z ${f(v.Z)} ${big ? "m" : "mm"}`;
}
function relabelSection() {
  const n = axisNames();
  [["x", `Width (${n[0]})`], ["y", `Height (${n[1]})`], ["z", `Depth (${n[2]})`]].forEach(([k, t]) => {
    const b = document.querySelector(`#cvSheet [data-axis="${k}"]`); if (b) b.textContent = t;
  });
}
function axisLabel(letter, color) {
  const c = document.createElement("canvas"); c.width = c.height = 64;
  const g = c.getContext("2d"); g.font = "600 44px 'IBM Plex Mono', monospace"; g.textAlign = "center"; g.textBaseline = "middle";
  g.fillStyle = "#" + color.toString(16).padStart(6, "0"); g.fillText(letter, 32, 34);
  const tex = new THREE.CanvasTexture(c); tex.colorSpace = THREE.SRGBColorSpace;
  const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, depthTest: false, transparent: true, toneMapped: false }));
  sp.renderOrder = 12; return sp;
}
function axisGroup(len, labelScale, thin, up = UP.axis) {
  const grp = new THREE.Group();
  for (const a of axesFor(up)) {
    const dir = new THREE.Vector3(...a.dir);
    let bar;
    if (thin) {
      bar = new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), dir.clone().multiplyScalar(len)]),
        new THREE.LineBasicMaterial({ color: a.color, depthTest: false, transparent: true, opacity: 0.55, toneMapped: false }));
    } else {
      bar = new THREE.Mesh(new THREE.CylinderGeometry(0.045, 0.045, len, 10), new THREE.MeshBasicMaterial({ color: a.color, toneMapped: false }));
      bar.position.copy(dir.clone().multiplyScalar(len / 2));
      bar.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir);
    }
    bar.renderOrder = 11; grp.add(bar);
    const sp = axisLabel(a.name, a.color); sp.position.copy(dir.clone().multiplyScalar(len * 1.22)); sp.scale.setScalar(labelScale); grp.add(sp);
  }
  return grp;
}
/* (Re)builds the axis lines in a scene and the gizmo scene. `rig` is the main viewer V or a live chat card. */
function initAxes(rig, up = UP.axis) {
  rig.axisMode = up;
  if (rig.axesObj) { rig.scene.remove(rig.axesObj); disposeObject(rig.axesObj); }
  rig.axesObj = axisGroup(46, 6, true, up); rig.axesObj.visible = rig.axesOn !== false; rig.scene.add(rig.axesObj);
  if (!rig.gscene) { rig.gscene = new THREE.Scene(); rig.gcam = new THREE.PerspectiveCamera(32, 1, 0.1, 30); }
  for (const o of [...rig.gscene.children]) { rig.gscene.remove(o); disposeObject(o); }
  rig.gscene.add(axisGroup(1, 0.42, false, up));
}
/* the small orientation gizmo in the corner: drawn after the model, from the same viewing direction */
function drawGizmo(rig, r, camera, target, maxSize) {
  const size = r.getSize(rig.gSize || (rig.gSize = new THREE.Vector2()));
  const s = Math.max(44, Math.min(maxSize, size.x * 0.28, size.y * 0.4)), pad = 8, y0 = size.y - s - pad;
  rig.gcam.position.copy(camera.position).sub(target).normalize().multiplyScalar(4.4);
  rig.gcam.up.copy(camera.up); rig.gcam.lookAt(0, 0, 0);
  r.autoClear = false; r.setScissorTest(true);
  r.setViewport(pad, y0, s, s); r.setScissor(pad, y0, s, s);
  r.clearDepth(); r.render(rig.gscene, rig.gcam);
  r.setScissorTest(false); r.setViewport(0, 0, size.x, size.y); r.autoClear = true;
}
/* Moves the main viewer to `up`: button text, section labels, axis lines and gizmo. */
function syncUp(up) {
  UP.axis = up;
  const t = $("tUp"); if (t) { t.textContent = upLabel(); t.title = `Up axis: ${upLabel()}. Click to switch.`; }
  relabelSection();
  if (V.ready && V.axisMode !== up) initAxes(V, up);
}
/* A file attached from the computer starts with its format's usual up axis (STL: Z, OBJ, GLB, 3MF: Y). Switching turns it in place. */
const fileTurn = (f) => f.up === f.native ? 0 : (f.native === "z" ? Math.PI / 2 : -Math.PI / 2);
function refitFile() { const f = V.fileCtx; if (f) { f.pivot.rotation.x = fileTurn(f); viewerPlace(f.pivot, true); } }
/* forMain: the button in the main viewer tools. If it is showing an attached file, only that file turns.
   Otherwise (or from a live chat card) the choice is for designs and is remembered. */
function toggleUp(forMain = true) {
  if (forMain && V.fileCtx) { V.fileCtx.up = V.fileCtx.up === "z" ? "y" : "z"; syncUp(V.fileCtx.up); refitFile(); return; }
  UP.pref = UP.pref === "z" ? "y" : "z";
  try { localStorage.setItem("nitocad.up", UP.pref); } catch (_) { /* fine */ }
  if (!V.fileCtx) syncUp(UP.pref);
  const c = chat();
  if (c) { mountCardViewers(c); if (V.mesh && !V.fileCtx && S.activePartId) viewerShow(partOf(c, S.activePartId)); }
}
function viewerInit() {
  if (V.ready) return;
  const el = $("cvStage");
  V.scene = new THREE.Scene(); V.scene.background = new THREE.Color(0xEDF2F4);
  V.camera = new THREE.PerspectiveCamera(40, 1, 0.1, 2000);
  V.persp = V.camera; V.ortho = new THREE.OrthographicCamera(-50, 50, 50, -50, 0.1, 2000);
  V.plane = new THREE.Plane(new THREE.Vector3(0, -1, 0), 0);
  V.renderer = new THREE.WebGLRenderer({ antialias: true });
  V.renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 2));
  el.insertBefore(V.renderer.domElement, el.firstChild);
  V.controls = new OrbitControls(V.camera, V.renderer.domElement);
  V.controls.enableDamping = true;
  // the studio environment does most of the lighting, so these two only add shape and a shadow
  V.scene.add(new THREE.HemisphereLight(0xffffff, 0xb7c3d1, 0.35));
  const dl = new THREE.DirectionalLight(0xffffff, 1.6); dl.position.set(60, 90, 50); V.scene.add(dl);
  applyRealisticLook(V.scene, V.renderer, dl);
  V.gridObj = new THREE.GridHelper(160, 16, 0xb7c3d1, 0xd5dde6); V.scene.add(V.gridObj);
  V.axesOn = true; initAxes(V);
  new ResizeObserver(viewerFit).observe(el);
  apWirePick();
  V.ready = true;
}
function viewerFit() {
  if (!V.ready) return;
  const el = $("cvStage"), w = el.clientWidth, h = el.clientHeight;
  if (!w || !h) return;
  V.renderer.setSize(w, h); V.persp.aspect = w / h; V.persp.updateProjectionMatrix();
  const half = V.orthoHalf || 50, a = w / h;
  Object.assign(V.ortho, { left: -half * a, right: half * a, top: half, bottom: -half }); V.ortho.updateProjectionMatrix();
}
function viewerLoop() { if (!V.running) return; requestAnimationFrame(viewerLoop); V.controls.update(); V.renderer.render(V.scene, V.camera); if (V.axesOn) drawGizmo(V, V.renderer, V.camera, V.controls.target, 96); }
function viewerReset() {
  if (!V.ready) return;
  const y = V.mesh ? V.mesh.userData.midY || 0 : 0;
  V.camera.position.set(95, 80 + y, 95); V.controls.target.set(0, y, 0);
  if (V.camera === V.ortho) { V.ortho.zoom = 1; V.orthoHalf = V.camera.position.distanceTo(V.controls.target) * Math.tan(THREE.MathUtils.degToRad(V.persp.fov / 2)); viewerFit(); V.ortho.updateProjectionMatrix(); }
  V.controls.update();
}
/* ---- inspect tools: orthographic view, section cut, explode ---- */
const SEC = { on: false, axis: "y", t: 0.5, flip: false };
function setOrtho(on) {
  if (!V.ready || on === (V.camera === V.ortho)) return;
  const from = V.camera, tgt = V.controls.target, half = Math.tan(THREE.MathUtils.degToRad(V.persp.fov / 2));
  const to = on ? V.ortho : V.persp;
  if (on) { V.orthoHalf = from.position.distanceTo(tgt) * half; V.ortho.zoom = 1; to.position.copy(from.position); }
  else { const dir = from.position.clone().sub(tgt).normalize(); to.position.copy(tgt).addScaledVector(dir, V.orthoHalf / (V.ortho.zoom * half)); }
  to.quaternion.copy(from.quaternion);
  V.camera = to; V.controls.object = to; viewerFit(); to.updateProjectionMatrix(); V.controls.update();
}
function setSides(double) {
  if (!V.mesh) return;
  V.mesh.traverse((o) => { if (o.isMesh && o.material) { o.material.side = double ? THREE.DoubleSide : THREE.FrontSide; o.material.needsUpdate = true; } });
}
function applySection() {
  if (!V.ready) return;
  if (!SEC.on || !V.bounds) { V.renderer.clippingPlanes = []; setSides(false); return; }
  const i = { x: 0, y: 1, z: 2 }[SEC.axis], lo = V.bounds.min.getComponent(i), hi = V.bounds.max.getComponent(i), s = lo + SEC.t * (hi - lo);
  const n = new THREE.Vector3(); n.setComponent(i, SEC.flip ? 1 : -1);
  V.plane.normal.copy(n); V.plane.constant = SEC.flip ? -s : s;     // keeps the side where normal . point + constant >= 0
  V.renderer.clippingPlanes = [V.plane]; setSides(true);
}
/* Pull the model apart into its separate solids. The preview mesh is one object, so the solids are found by which triangles touch. */
function explodeSetup() {
  if (V.islands !== undefined) return V.islands;
  V.islands = null;
  let base = null; if (V.mesh) V.mesh.traverse((o) => { if (o.isMesh && !base) base = o; });
  if (!base) return null;
  const geo = base.geometry.index ? base.geometry.toNonIndexed() : base.geometry;
  const pos = geo.attributes.position.array, nor = geo.attributes.normal ? geo.attributes.normal.array : null;
  const { islands, bounds, diag } = splitIslands(pos, null);
  if (islands.length < 2) return null;
  const centre = [0, 1, 2].map((a) => (bounds.lo[a] + bounds.hi[a]) / 2), group = new THREE.Group(), parts = [];
  islands.forEach((isl, n) => {
    const p = new Float32Array(isl.tris.length * 9), q = nor ? new Float32Array(isl.tris.length * 9) : null;
    isl.tris.forEach((t, i) => { p.set(pos.subarray(9 * t, 9 * t + 9), 9 * i); if (q) q.set(nor.subarray(9 * t, 9 * t + 9), 9 * i); });
    const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.BufferAttribute(p, 3));
    if (q) g.setAttribute("normal", new THREE.BufferAttribute(q, 3)); else g.computeVertexNormals();
    const part = new THREE.Group(), m = new THREE.Mesh(g, base.material); m.castShadow = true; part.add(m);
    part.add(new THREE.LineSegments(new THREE.EdgesGeometry(g, 30), new THREE.LineBasicMaterial({ color: 0x1f2630, transparent: true, opacity: 0.5 })));
    group.add(part);
    let d = [isl.mid[0] - centre[0], isl.mid[1] - centre[1], isl.mid[2] - centre[2]]; const L = Math.hypot(d[0], d[1], d[2]);
    if (L < diag * 0.02) d = n === 0 ? [0, 0, 0] : [0, n % 2 ? -1 : 1, 0];   // parts sharing a centre (a gear on its shaft) separate along the height
    else d = d.map((v) => v / L);
    parts.push({ part, d });
  });
  base.parent.add(group);
  V.islands = { group, parts, diag, root: base.parent };
  return V.islands;
}
function explodeApply(t) {
  const e = V.islands; if (!e) return;
  const split = t > 0 || !!e.panel;            // the panel works on the separate parts, so it keeps them showing with the slider at 0
  e.root.children.forEach((ch) => { ch.visible = ch === e.group ? split : !split; });
  const k = e.abs ? 1 : e.diag * 0.7;           // real parts carry their own pull distance in mm; cut islands scale with the size
  for (const { part, d } of e.parts) part.position.set(d[0] * t * k, d[1] * t * k, d[2] * t * k);
  applyWire();
}
/* Explode from the REAL parts. The server tessellates each part of the assembly on its own and says how far each one has
   to move to clear the others, so the pieces are exactly the parts list (not whatever triangles happen to touch).
   Returns the same shape as explodeSetup, or null when the server cannot (not an assembly, no CAD kernel, offline). */
async function explodeSetupReal() {
  if (V.islands) return V.islands;
  const c = chat(), part = c && S.activePartId ? partOf(c, S.activePartId) : null;
  if (!c || !c.remote || !part || part.partType !== "assembly") return null;
  const tok = V.token;
  const r = await api("GET", `/chats/${c.id}/parts/${part.id}/explode-mesh`, null, 90000);
  if (tok !== V.token || !V.mesh) return null;      // another part was opened while this loaded
  if (!r.ok || !r.data || !r.data.ok || !(r.data.parts || []).length) return null;
  let base = null; V.mesh.traverse((o) => { if (o.isMesh && !base) base = o; });
  if (!base) return null;
  const group = new THREE.Group(), parts = [];
  for (const p of r.data.parts) {
    const bin = atob(p.pos), buf = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
    const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(buf.buffer), 3));
    g.computeVertexNormals(); g.rotateX(-Math.PI / 2);                         // the same turn the STL preview gets (CAD Z is up)
    // its own material, so the assembly panel can ghost or highlight this part alone; the finish follows the part's material
    const node = new THREE.Group(), m = new THREE.Mesh(g, p.material ? materialFor(p.material) : base.material.clone()); m.castShadow = true; node.add(m);
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(g, 30), new THREE.LineBasicMaterial({ color: 0x1f2630, transparent: true, opacity: 0.5 }));
    node.add(edges);
    group.add(node);
    const [ox, oy, oz] = p.off;
    parts.push({ part: node, d: [ox, oz, -oy], name: p.name, label: p.label || p.name, material: p.material || "", mesh: m, edges });   // CAD (x, y, z) -> viewer (x, z, -y)
  }
  base.parent.add(group);
  V.islands = { group, parts, diag: r.data.diag, root: base.parent, abs: true, warnings: r.data.warnings || [], tree: r.data.tree || null };
  return V.islands;
}
function sheetSync() {
  const sheet = $("cvSheet"); sheet.hidden = !(SEC.on || V.exp);
  sheet.querySelector('[data-row="section"]').hidden = !SEC.on; sheet.querySelector('[data-row="explode"]').hidden = !V.exp;
}
function resetInspect() {
  SEC.on = false; SEC.flip = false; SEC.t = 0.5; V.exp = false;
  $("secT").value = 50; $("expT").value = 40;
  ["tSection", "tExplode"].forEach((id) => $(id).setAttribute("aria-pressed", "false"));
  if (V.ready) V.renderer.clippingPlanes = [];
  apReset();
  sheetSync();
}
/* ---- assembly panel: parts tree, show and hide, isolate, ghost, click to select ---- */
const AP = { open: false, state: Panel.initialState(), rows: [], byName: new Map(), lookup: new Map(), down: null };
const hex6 = (n) => "#" + (n & 0xffffff).toString(16).padStart(6, "0");
function apReset() {
  AP.open = false; AP.state = Panel.initialState(); AP.rows = []; AP.byName = new Map(); AP.lookup = new Map();
  const el = $("cvParts"); if (el) el.hidden = true;
  const b = $("tParts"); if (b) b.setAttribute("aria-pressed", "false");
}
/* Apply what the panel says to the viewer: which parts show, which are see-through, which is highlighted. */
function apApply() {
  const e = V.islands; if (!AP.open || !e || !e.abs) return;
  const states = Panel.partStates(e.parts.map((p) => p.name), AP.state);
  for (const p of e.parts) {
    const st = states.get(p.name); if (!st) continue;
    p.part.visible = st.visible;
    const mat = p.mesh.material, ghost = st.opacity < 1;
    mat.transparent = ghost; mat.opacity = st.opacity; mat.depthWrite = !ghost;
    if (mat.emissive) { mat.emissive.setHex(st.selected ? 0x2f7de1 : 0x000000); mat.emissiveIntensity = st.selected ? 0.4 : 1; }
    mat.needsUpdate = true;
    p.edges.material.opacity = ghost ? 0.5 * st.opacity : 0.5;
  }
  applyWire();
}
function apRender() {
  const e = V.islands; if (!AP.open || !e) return;
  const names = e.parts.map((p) => p.name), c = Panel.counts(names, AP.state);
  $("apList").innerHTML = Panel.rowsHtml(AP.rows, AP.state, esc, (n) => { const p = AP.byName.get(n); return hex6(finishFor(p && p.material).color); });
  $("apCount").textContent = c.hidden ? `${c.shown} of ${c.total} showing` : `${c.total} parts`;
  const g = $("apGhost"); g.setAttribute("aria-pressed", String(AP.state.ghost));
  const sel = AP.state.selected && AP.byName.get(AP.state.selected);
  $("apDetail").innerHTML = sel ? Panel.detailHtml({ name: sel.name, label: sel.label, material: sel.material }, esc) : "";
  apApply();
}
function apDispatch(action) {
  const e = V.islands; if (!AP.open || !e) return;
  AP.state = Panel.reduce(AP.state, { names: e.parts.map((p) => p.name), ...action });
  apRender();
}
async function apOpen() {
  const btn = $("tParts");
  if (!V.mesh || btn.disabled) return;
  btn.disabled = true;
  let real = null;
  try { viewerStatus("Loading the parts", true); real = await explodeSetupReal(); } catch (_) { real = null; }
  viewerStatus(""); btn.disabled = false;
  if (!V.mesh) return;
  if (!real) { toast("The parts list is for assemblies built from separate parts, and this is one solid."); return; }
  AP.open = true; AP.state = Panel.initialState();
  AP.rows = Panel.buildTree(real.parts.map((p) => ({ name: p.name, label: p.label })), real.tree);
  AP.byName = new Map(real.parts.map((p) => [p.name, p]));
  AP.lookup = new Map(real.parts.map((p) => [p.part, p.name]));
  real.panel = true; explodeApply(V.exp ? $("expT").value / 100 : 0);
  btn.setAttribute("aria-pressed", "true"); $("cvParts").hidden = false;
  apRender();
}
function apClose() {
  const e = V.islands;
  if (e && AP.open) {                                   // put every part back the way the plain view had it
    AP.state = Panel.initialState(); apApply(); e.panel = false; explodeApply(V.exp ? $("expT").value / 100 : 0);
  }
  apReset();
}
/* A click (not a drag) on the model selects the part under it; a click on nothing lets go. Parts that are ghosted are
   passed over in favour of what is behind them, so a part inside another can be picked without hiding the outside one. */
function apPick(ev) {
  const e = V.islands; if (!AP.open || !e || !e.abs) return;
  const r = V.renderer.domElement.getBoundingClientRect();
  const ray = new THREE.Raycaster();
  ray.setFromCamera(new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -(((ev.clientY - r.top) / r.height) * 2 - 1)), V.camera);
  const states = Panel.partStates(e.parts.map((p) => p.name), AP.state);
  const live = e.parts.filter((p) => states.get(p.name).visible).map((p) => p.mesh);
  const hits = ray.intersectObjects(live, false);
  const named = hits.map((h) => ({ name: Panel.nameFromObject(h.object, AP.lookup), d: h.distance })).filter((h) => h.name);
  const solid = named.find((h) => states.get(h.name).opacity === 1) || named[0];
  const name = solid ? solid.name : null;
  if (name === null) { if (AP.state.selected) apDispatch({ type: "select", name: AP.state.selected }); return; }
  apDispatch({ type: "select", name });
}
function apWirePick() {
  const dom = V.renderer.domElement;
  dom.addEventListener("pointerdown", (ev) => { AP.down = { x: ev.clientX, y: ev.clientY, t: performance.now() }; });
  dom.addEventListener("pointerup", (ev) => {
    const d = AP.down; AP.down = null;
    if (AP.open && d && Math.hypot(ev.clientX - d.x, ev.clientY - d.y) < 6 && performance.now() - d.t < 600) apPick(ev);
  });
}
function viewerStatus(msg, loading) {
  const stage = $("cvStage"); let el = stage.querySelector(".cv-load");
  if (!msg) { if (el) el.remove(); return; }
  if (!el) { el = document.createElement("div"); el.className = "cv-load"; el.innerHTML = "<i></i><span></span>"; stage.appendChild(el); }
  el.querySelector("i").style.display = loading ? "" : "none";
  el.querySelector("span").textContent = msg;
}
function applyWire() { if (V.mesh) setWireframe(V.mesh, V.wire); }
function viewerPlace(obj, keep) {
  if (V.mesh) { V.scene.remove(V.mesh); if (!keep) disposeObject(V.mesh); }
  const wrap = new THREE.Group(); wrap.add(obj);
  const b0 = new THREE.Box3().setFromObject(wrap), size = b0.getSize(new THREE.Vector3());
  const k = 70 / (Math.max(size.x, size.y, size.z) || 1);
  wrap.scale.setScalar(k);
  const b1 = new THREE.Box3().setFromObject(wrap), c = b1.getCenter(new THREE.Vector3());
  wrap.position.set(-c.x, -b1.min.y, -c.z);
  wrap.userData.midY = (b1.max.y - b1.min.y) / 2;
  V.mesh = wrap; V.scene.add(wrap); applyWire(); viewerReset(); viewerStatus("");
  V.bounds = new THREE.Box3().setFromObject(wrap); V.islands = undefined; resetInspect();
  const d = $("cvDim"); d.hidden = false; d.textContent = dimText(size);
}
async function viewerShow(part) {
  V.fileCtx = null; syncUp(UP.pref);
  $("cvEmpty").hidden = !!part;
  if (!part) { if (V.mesh) { V.scene.remove(V.mesh); V.mesh = null; } $("cvDim").hidden = true; return; }
  viewerInit(); viewerFit();
  if (!V.running) { V.running = true; viewerLoop(); }
  const token = ++V.token;
  viewerStatus("Loading part", true);
  try {
    let obj;
    if (part.demoKind) { await sleep(250); obj = Demo.geometry(part.demoKind, part.params); }
    else {
      const geo = prepareStlGeometry(new STLLoader().parse(await fetchStl(part, false)));
      geo.center(); geo.rotateX(-Math.PI / 2);
      obj = upTurn(buildPartObject(geo, part.material));
    }
    if (token !== V.token) return;
    viewerPlace(obj);
  } catch (e) { if (token === V.token) viewerStatus(e.message || "Could not load the part.", false); }
}

/* ============================================================ rendering: sidebar */
function groupLabel(ts) {
  const d = (Date.now() - ts) / 864e5;
  return d < 1 ? "Today" : d < 2 ? "Yesterday" : d < 8 ? "Previous 7 days" : "Earlier";
}
function renderSide() {
  const list = $("chatList");
  const real = S.chats.filter((c) => c.messages.length || c.count);
  const search = $("chatSearch"), q = (search.value || "").trim().toLowerCase();
  search.hidden = real.length < 5 && !q;                              // a short list needs no search box
  if (!real.length) { list.innerHTML = '<div class="chat-empty">Your designs will show up here. Start one with a message.</div>'; return; }
  const shown = q ? real.filter((c) => String(c.title || "").toLowerCase().includes(q)) : real;
  if (!shown.length) { list.innerHTML = `<div class="chat-empty">No designs match "${esc(search.value.trim())}".</div>`; return; }
  let html = "", last = "";
  shown.forEach((c) => {
    const g = groupLabel(c.updatedAt);
    if (g !== last) { html += `<div class="chat-group">${g}</div>`; last = g; }
    html += `<div class="chat-item${c.id === S.activeId ? " active" : ""}"><button class="chat-open" data-open="${c.id}">${esc(c.title)}</button>` +
      `<button class="chat-del" data-del="${c.id}" aria-label="Delete ${esc(c.title)}"><svg class="icon" viewBox="0 0 24 24"><path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13"/></svg></button></div>`;
  });
  list.innerHTML = html;
}

/* ============================================================ rendering: thread */
const STARTERS = [
  ["Motor mount", "Mounting bracket for a 50mm stepper motor, 4 holes, 5mm fillets, 3mm thick"],
  ["Spur gear", "Gear with 24 teeth, module 2, 10mm thick, 6mm bore"],
  ["Enclosure", "Box enclosure 100x80x50mm, 3mm walls, with lid"],
  ["Drive shaft", "Shaft 12mm diameter, 120mm long, 1mm chamfer"]
];
function thumbSvg(kind) {
  const s = '<svg viewBox="0 0 84 68" fill="none" stroke="#1C1C1E" stroke-width="1.4" stroke-linejoin="round">';
  const shapes = {
    gear: '<circle cx="42" cy="34" r="20" fill="#fff"/><circle cx="42" cy="34" r="6"/><path d="M42 10v6M42 52v6M18 34h6M60 34h6M25 17l4 4M55 47l4 4M59 17l-4 4M29 47l-4 4"/>',
    shaft: '<rect x="8" y="27" width="68" height="14" rx="2" fill="#fff"/><path d="M14 27v14M70 27v14"/>',
    box: '<path d="M14 26l28-12 28 12v22L42 60 14 48z" fill="#fff"/><path d="M14 26l28 12 28-12M42 38v22"/>',
    assembly: '<rect x="10" y="46" width="64" height="10" rx="1" fill="#fff"/><path d="M24 46V24h12v12h22v10" fill="#fff"/><circle cx="30" cy="31" r="2"/><path d="M58 36v-8l8 4z"/>',
    code: '<rect x="12" y="14" width="60" height="40" rx="4" fill="#fff"/><path d="M32 26l-9 8 9 8M52 26l9 8-9 8M45 22l-6 24"/>',
    bracket: '<path d="M18 18h14v28h34v10H18z" fill="#fff"/><circle cx="25" cy="27" r="2"/><circle cx="25" cy="42" r="2"/><circle cx="48" cy="51" r="2"/><circle cx="60" cy="51" r="2"/>'
  };
  return s + (shapes[kind] || shapes.box) + "</svg>";      // an unknown kind gets a neutral solid, not a bracket
}
function kindOf(part) {
  if (part.partType === "assembly") return "assembly";
  if (part.partType === "codegen") return "code";           // written as code: the shape is not known to the card
  if (part.demoKind) return part.demoKind;
  const t = String(part.partType || "");
  return /gear/.test(t) ? "gear" : /shaft/.test(t) ? "shaft" : /box|enclosure/.test(t) ? "box" : /bracket|plate|flange|mount|angle/.test(t) ? "bracket" : "box";
}
function para(text) { return String(text).split(/\n\n+/).map((t) => "<p>" + esc(t).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\n/g, "<br>") + "</p>").join(""); }
const ASSIST_AVA = '<div class="ava"><img src="logo-mark.png" alt=""></div>';

function partCardHtml(c, part, isLatest, isNewest) {
  const vers = versionsOf(c, part), v = vers.findIndex((p) => p.id === part.id) + 1;
  const editable = !!isNewest && part.partType !== "assembly";
  const chips = part.partType === "assembly" ? assemblyChips(part) : isCodegen(part) ? codegenChips(part) : buildingChips(part, !!isNewest) || Object.entries(part.params).slice(0, 4).map(([k, val]) => {
    const label = `${esc(k.replace(/_mm$/, "").replace(/_/g, " "))} ${esc(val)}${/_mm$/.test(k) ? " mm" : ""}`;
    return editable && typeof val === "number" ? `<span class="spec-chip editable" role="button" tabindex="0" data-edit-param="${esc(k)}" data-val="${esc(val)}" title="Tap to change">${label}</span>` : `<span class="spec-chip">${label}</span>`;
  }).join("");
  return `<div class="part"><div class="part-3d${isNewest ? " live" : ""}" data-3d="${part.id}">${thumbSvg(kindOf(part))}<span class="p3d-hint">${isNewest ? "Tap the model to rotate it · tap a value to change it" : ""}</span></div>` +
    `<button class="part-top" data-part="${part.id}" aria-label="Open ${esc(part.title)} in viewer">` +
    `<div class="part-meta"><div class="part-title">${esc(part.title)} <span class="ver">v${v}</span></div><div class="part-specs">${chips}</div></div>` +
    `<span class="part-open">Open <svg class="icon" viewBox="0 0 24 24" style="width:14px;height:14px"><path d="M9 6l6 6-6 6"/></svg></span></button>` +
    `<div class="part-actions">` + (part.paid
      ? `<button class="chip" data-export="${part.id}">Download files</button>`
      : `<button class="btn btn-primary btn-sm" data-generate="${part.id}">Generate files</button><span class="preview-tag">Free preview</span>`) + `</div></div>` +
    (isLatest ? followupsHtml(part) : "");
}
/* A building's card leads with floors, roof and footprint. Tapping the roof switches it between gable and flat. */
function buildingChips(part, live) {
  if (part.partType !== "building") return null;
  const p = part.params, roof = String(p.roof_type || "gable"), out = [];
  const num = (k, label, unit) => p[k] == null ? "" : (live && typeof p[k] === "number"
    ? `<span class="spec-chip editable" role="button" tabindex="0" data-edit-param="${k}" data-val="${esc(p[k])}" title="Tap to change">${label} ${esc(p[k])}${unit}</span>`
    : `<span class="spec-chip">${label} ${esc(p[k])}${unit}</span>`);
  out.push(num("floors", "floors", ""));
  out.push(live ? `<span class="spec-chip editable" role="button" tabindex="0" data-say="${roof === "flat" ? "Use a gable roof at 30 degrees" : "Use a flat roof"}" title="Tap to switch roof">roof ${esc(roof)}</span>` : `<span class="spec-chip">roof ${esc(roof)}</span>`);
  if (roof === "gable") out.push(num("roof_pitch_deg", "pitch", "°"));
  out.push(num("width_mm", "width", " mm"), num("depth_mm", "depth", " mm"));
  return out.filter(Boolean).join("");
}
function followupsHtml(part) {
  // A build shown in steps (any kind, not only vehicles): the chips walk through the steps.
  if (part.spec && part.spec.stage && part.spec.stage.target) {
    const set = ["Next step", "Finish the whole thing", "What are the weak points?"];
    return '<div class="followups">' + set.map((t) => `<button class="chip" data-say="${esc(t)}">${esc(t)}</button>`).join("") + "</div>";
  }
  if (part.partType === "building") {
    const roof = String(part.params.roof_type || "gable"), floors = Number(part.params.floors) || 1;
    const set = [roof === "flat" ? "Use a gable roof at 30 degrees" : "Use a flat roof", floors < 4 ? `Make it ${floors + 1} floors` : "Make it 2 floors", roof === "gable" ? "Make the roof steeper, 35 degrees" : "Add a study"];
    return '<div class="followups">' + set.map((t) => `<button class="chip" data-say="${esc(t)}">${esc(t)}</button>`).join("") + "</div>";
  }
  if (isVehicle(part)) {
    const staged = part.spec && part.spec.parameters && part.spec.parameters.stage;
    const set = staged ? ["Next step", "Finish the whole thing", "What are the weak points?"]
      : ["Make the wheel diameter 450 mm", "Add a second axle", "What are the weak points?"];
    return '<div class="followups">' + set.map((t) => `<button class="chip" data-say="${esc(t)}">${esc(t)}</button>`).join("") + "</div>";
  }
  const k = kindOf(part);
  const set = { assembly: ["Make the base plate thicker", "Add another part on top", "Move the second part to the edge"], gear: ["Add 4 lightening holes", "Make the bore 8 mm", "Use 30 teeth"], shaft: ["Add a keyway", "Make it 150 mm long", "Add a 2 mm chamfer"], box: ["Add 4 corner screw posts", "Make the walls 4 mm", "Add a vent slot"], bracket: ["Make it thicker", "Add 2 more holes", "Use 8 mm fillets"] }[k];
  return '<div class="followups">' + set.map((t) => `<button class="chip" data-say="${esc(t)}">${esc(t)}</button>`).join("") + "</div>";
}
/* ============================================================ Home (the screen before a design has started) */
const homeStore = (() => { try { return window.localStorage; } catch (e) { return { getItem() { return null; }, setItem() {} }; } })();
let homeOb = Home.readOnboarding(homeStore);
/* Guided / Professional: one project, two ways to look at it. An explicit choice is remembered; until then it follows how experienced the person said they are. */
let workspaceMode = Modes.readMode(homeStore, homeOb.level);
function renderModeSwitch() { $("modeSwitch").innerHTML = Modes.modeSwitchHtml(workspaceMode, esc); document.documentElement.dataset.mode = workspaceMode; }
function setMode(m) {
  if (!Modes.MODES.some((x) => x.id === m) || m === workspaceMode) return;
  workspaceMode = m; Modes.saveMode(homeStore, m);
  renderModeSwitch(); renderCanvas();
}
function modeSpecsHtml(part, c) {
  const vers = versionsOf(c, part);
  const ctx = { esc, versions: vers.map((p) => ({ id: p.id, title: p.title })), currentId: part.id, hasRequirements: Array.isArray(part.reqResults) && part.reqResults.length > 0 };
  return workspaceMode === "guided" ? Modes.guidedHtml(part, ctx) : Modes.professionalHtml(part, ctx);
}
function homeTiers() {
  if (!S.ai) return [];
  const cur = S.ai.tiers.find((x) => x.models.some((m) => m.id === S.model)) || S.ai.tiers[0];
  return S.ai.tiers.map((t) => ({ id: t.id, label: tierName(t), on: t.id === cur.id, usable: tierUsable(t), meta: tierMeta(t) }));
}
function homeData(typed) {
  const s = Auth.getSession();
  // an idea typed on the landing page arrives in the composer, which Home hides: show it in Home's own prompt instead
  return { now: new Date(), identity: DEMO ? "" : (s && s.email) || "", onboarding: homeOb, tiers: homeTiers(), chats: S.chats, typed: typed || $("input").value || "", thumb: thumbSvg, esc };
}
function homeSend() {
  const box = $("homeInput"), text = box ? box.value.trim() : "";
  if (!text) { if (box) box.focus(); toast("Describe what you want to design first."); return; }
  $("input").value = "";                                            // the composer may hold the same idea from the landing page
  send(text);
}
function homeOnboard(patch) { homeOb = { ...homeOb, ...patch }; Home.saveOnboarding(homeStore, homeOb); renderThread(); }
function homeClick(e) {
  const t = e.target, hit = (sel) => t.closest(sel);
  let el;
  if ((el = hit("[data-home-send]"))) { homeSend(); return; }
  if ((el = hit("[data-home-attach]"))) { $("attach").click(); return; }
  if ((el = hit("[data-home-tier]"))) { setTier(el.dataset.homeTier); return; }
  if ((el = hit("[data-home-seed]"))) { const box = $("homeInput"); if (box) { box.value = el.dataset.homeSeed + ": "; box.focus(); box.setSelectionRange(box.value.length, box.value.length); } return; }
  if ((el = hit("[data-home-open]"))) {
    const btn = $("chatList").querySelector(`[data-open="${CSS.escape(el.dataset.homeOpen)}"]`);
    if (btn) btn.click(); else toast("I could not find that design. Open it from the menu.");
    return;
  }
  if ((el = hit("[data-home-nav]"))) {
    const to = el.dataset.homeNav;
    if (to === "projects") openSide(); else if (to === "templates") openTemplates(); else if (to === "credits") openCredits(); else $("thread").scrollTo({ top: 0, behavior: "smooth" });
    return;
  }
  if ((el = hit("[data-onb-field]"))) { homeOnboard({ field: homeOb.field === el.dataset.onbField ? null : el.dataset.onbField }); return; }
  if ((el = hit("[data-onb-level]"))) { homeOnboard({ level: homeOb.level === el.dataset.onbLevel ? null : el.dataset.onbLevel }); return; }
  if ((el = hit("[data-onb-done]"))) { homeOnboard({ done: true }); }
}

function renderThread(animateLast) {
  const inner = $("threadInner"), c = chat();
  $("main").classList.toggle("is-home", !c || !c.messages.length);
  if (!c || !c.messages.length) {
    closeLiveCard();
    const typed = ($("homeInput") || {}).value || "";          // keep what was being typed when Home redraws
    inner.innerHTML = Home.homeHtml(homeData(typed));
    return;
  }
  const latest = lastPart(c);
  inner.innerHTML = c.messages.map((m) => {
    if (m.role === "user") return `<div class="msg user"><div class="bubble">${esc(m.text)}</div></div>`;
    if (m.fileCard) return `<div class="msg">${ASSIST_AVA}<div class="reply" data-mid="${m.id}">${fileCardHtml(m)}</div></div>`;
    const part = m.partId ? partOf(c, m.partId) : null;
    let extra = "";
    if (part) extra = partCardHtml(c, part, latest && latest.id === part.id && m === c.messages[c.messages.length - 1], !!latest && latest.id === part.id);
    if (m.diff) extra = diffHtml(m.diff) + extra;
    if (m.needCredits) extra = needCreditsHtml();
    if (m.choices && m.choices.length && m === c.messages[c.messages.length - 1]) extra += choicesHtml(m.choices, m);
    if (m.retry && m === c.messages[c.messages.length - 1]) extra += `<div class="followups"><button class="chip" data-retry="${m.id}">Try again</button></div>`;
    return `<div class="msg">${ASSIST_AVA}<div class="reply" data-mid="${m.id}">${para(m.text)}${extra}</div></div>`;
  }).join("");
  mountCardViewers(c);
}

/* ============================================================ 3D in the chat */
/* The newest part in the chat is a live, rotatable model. Older versions show a still picture of the same model.
   The STL is fetched once per part and parsed fresh for each view, so closing one never breaks another. */
const stlCache = new Map();
async function stlBuffer(part) {
  const key = part.id + ":" + (part.jobId || part.demoKind || "");
  if (!stlCache.has(key)) stlCache.set(key, fetchStl(part, false).catch((e) => { stlCache.delete(key); throw e; }));
  return (await stlCache.get(key)).slice(0);
}
async function partModel(part, up = UP.pref) {
  if (part.demoKind) { await sleep(120); return Demo.geometry(part.demoKind, part.params); }
  const geo = prepareStlGeometry(new STLLoader().parse(await stlBuffer(part)));
  geo.center(); geo.rotateX(-Math.PI / 2);
  return upTurn(buildPartObject(geo, part.material), up);
}
function fitModel(obj) {
  const wrap = new THREE.Group(); wrap.add(obj);
  const b0 = new THREE.Box3().setFromObject(wrap), size = b0.getSize(new THREE.Vector3());
  wrap.scale.setScalar(70 / (Math.max(size.x, size.y, size.z) || 1));
  const b1 = new THREE.Box3().setFromObject(wrap), c = b1.getCenter(new THREE.Vector3());
  wrap.position.set(-c.x, -b1.min.y, -c.z);
  return { wrap, midY: (b1.max.y - b1.min.y) / 2, size };
}
function sizeLabel(size) { return dimText(size, UP.pref); }
function newStage(w, h, preserve) {
  const scene = new THREE.Scene(); scene.background = new THREE.Color(0xEDF2F4);
  const camera = new THREE.PerspectiveCamera(40, w / h, 0.1, 2000);
  const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: !!preserve });
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 2)); renderer.setSize(w, h);
  scene.add(new THREE.HemisphereLight(0xffffff, 0xb7c3d1, 0.35));
  const dl = new THREE.DirectionalLight(0xffffff, 1.6); dl.position.set(60, 90, 50); scene.add(dl);
  applyRealisticLook(scene, renderer, dl);
  return { scene, camera, renderer };
}
let liveCard = null, snapRig = null, snapChain = Promise.resolve();
const snapCache = new Map();
function closeLiveCard() {
  if (!liveCard) return;
  const l = liveCard; liveCard = null; l.dead = true;
  try { document.removeEventListener("pointerdown", l.away, true); l.ro.disconnect(); l.controls.dispose(); if (l.model) disposeObject(l.model); if (l.axesObj) disposeObject(l.axesObj); if (l.gscene) disposeObject(l.gscene); l.renderer.dispose(); l.renderer.forceContextLoss(); l.renderer.domElement.remove(); } catch (e) { /* already gone */ }
}
async function startLiveCard(host, part) {
  const w = host.clientWidth || 320, h = host.clientHeight || 230;
  const { scene, camera, renderer } = newStage(w, h, false);
  const dom = renderer.domElement; dom.className = "p3d-canvas"; host.appendChild(dom);
  const controls = new OrbitControls(camera, dom); controls.enableDamping = true; controls.dampingFactor = 0.12;
  const live = { scene, renderer, controls, model: null, dead: false, until: 0, running: false, active: false, axesOn: true };
  liveCard = live; initAxes(live, UP.pref);
  /* Passive until tapped, so a swipe over the model still scrolls the chat. */
  controls.enabled = false; dom.style.touchAction = "pan-y";
  /* Axes and Up buttons. They sit on top of the canvas, so their events must not reach the card (tap to activate) or the face picker. */
  const mkBtn = (cls, text, title) => {
    const b = document.createElement("button"); b.type = "button"; b.className = "p3d-btn " + cls; b.textContent = text; b.title = title;
    ["pointerdown", "pointerup", "click"].forEach((ev) => b.addEventListener(ev, (e) => e.stopPropagation())); host.appendChild(b); return b;
  };
  const axBtn = mkBtn("p3d-axes", "Axes", "Show or hide the X, Y and Z axes"); axBtn.setAttribute("aria-pressed", "true");
  axBtn.addEventListener("click", () => { live.axesOn = !live.axesOn; axBtn.setAttribute("aria-pressed", String(live.axesOn)); if (live.axesObj) live.axesObj.visible = live.axesOn; kick(100); });
  if (!part.demoKind) { const upBtn = mkBtn("p3d-up", upLabel(UP.pref), "Which axis points up in the file. Click to switch."); upBtn.addEventListener("click", () => toggleUp(false)); }
  const hint = host.querySelector(".p3d-hint"), done = document.createElement("button");
  done.type = "button"; done.className = "p3d-done"; done.textContent = "Done"; host.appendChild(done);
  const setActive = (on) => {
    live.active = on; controls.enabled = on; dom.style.touchAction = on ? "none" : "pan-y"; host.classList.toggle("active", on);
    if (hint) hint.textContent = on ? "Drag to rotate · tap a face to measure" : "Tap the model to rotate it · tap a value to change it";
    if (!on) clearPick();
  };
  /* Face picking: tap a face for its size, tap a second one for what lies between them. */
  const info = document.createElement("div"); info.className = "p3d-info"; info.hidden = true; host.appendChild(info);
  live.picks = []; live.marks = [];
  const clearPick = () => {
    for (const m of live.marks) { if (live.mesh) live.mesh.remove(m); m.geometry.dispose(); m.material.dispose(); }
    live.marks = []; live.picks = []; info.hidden = true; info.innerHTML = ""; if (hint) hint.style.display = "";
    kick(200);
  };
  const mark = (face, color) => {
    const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.BufferAttribute(live.analysis.trianglePositions(face), 3));
    const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.6, side: THREE.DoubleSide, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 }));
    live.mesh.add(m); live.marks.push(m);
  };
  const showPick = () => {
    const [a, b] = live.picks;
    const d = b ? describePair(a, b) : describeFace(a);
    if (!d) return;
    info.hidden = false; if (hint) hint.style.display = "none";
    const canResize = !b && d.isHole && !onEngine();
    info.innerHTML = `<b>${esc(d.title)}</b>` + d.lines.map((l) => `<span>${esc(l)}</span>`).join("") +
      (b ? "" : "<em>Tap another face to measure to it</em>") +
      `<div class="p3d-info-actions">${canResize ? '<button type="button" data-p3d="resize">Change size</button>' : ""}<button type="button" data-p3d="clear">Clear</button></div>`;
    info._diameter = d.diameter;
  };
  info.addEventListener("click", (e) => {
    const b = e.target.closest("[data-p3d]"); if (!b) return; e.stopPropagation();
    if (b.dataset.p3d === "clear") { clearPick(); return; }
    if (b.dataset.p3d === "resize") {
      const old = +info._diameter.toFixed(2);
      info.querySelector(".p3d-info-actions").innerHTML = `<input type="number" step="any" inputmode="decimal" value="${old}" aria-label="New diameter in mm"><button type="button" data-p3d="apply">Set</button>`;
      info.querySelector("input").focus();
    } else if (b.dataset.p3d === "apply") {
      const v = Number(info.querySelector("input").value), old = +info._diameter.toFixed(2);
      if (v > 0 && v !== old) send(`Change the ${old} mm hole to ${v} mm`);
    }
  });
  live.pick = (e) => {
    if (!live.mesh) return;
    if (!live.analysis) { try { const g = live.mesh.geometry; live.analysis = analyzeMesh(g.attributes.position.array, g.index ? g.index.array : null); } catch (err) { return; } }
    const r = dom.getBoundingClientRect();
    const ray = new THREE.Raycaster(); ray.setFromCamera(new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -(((e.clientY - r.top) / r.height) * 2 - 1)), camera);
    const hit = ray.intersectObject(live.mesh, false)[0];
    const face = hit && live.analysis.faceAt(hit.faceIndex);
    if (!face) return;
    if (live.picks.length >= 2) clearPick();
    live.picks.push(face); mark(face, live.picks.length === 1 ? 0xe8601c : 0x2f7de1);
    showPick(); kick(300);
  };
  let down = null;
  dom.addEventListener("pointerdown", (e) => { down = { x: e.clientX, y: e.clientY, t: performance.now() }; });
  dom.addEventListener("pointerup", (e) => {
    if (live.active && down && Math.hypot(e.clientX - down.x, e.clientY - down.y) < 6 && performance.now() - down.t < 600) live.pick(e);
    down = null;
  });
  host.addEventListener("click", (e) => { if (e.target.closest(".p3d-done")) setActive(false); else if (!live.active) setActive(true); });
  live.away = (e) => { if (live.active && !host.contains(e.target)) setActive(false); };
  document.addEventListener("pointerdown", live.away, true);
  const frame = () => {
    if (live.dead) return;
    controls.update(); renderer.render(scene, camera);
    if (live.axesOn) drawGizmo(live, renderer, camera, controls.target, 64);
    if (performance.now() < live.until) requestAnimationFrame(frame); else live.running = false;
  };
  const kick = (ms) => { live.until = Math.max(live.until, performance.now() + ms); if (!live.running && !live.dead) { live.running = true; requestAnimationFrame(frame); } };
  controls.addEventListener("start", () => kick(600)); controls.addEventListener("change", () => kick(500));
  live.ro = new ResizeObserver(() => { const nw = host.clientWidth, nh = host.clientHeight; if (nw && nh) { renderer.setSize(nw, nh); camera.aspect = nw / nh; camera.updateProjectionMatrix(); kick(300); } });
  live.ro.observe(host);
  try {
    const obj = await partModel(part);
    if (live.dead) { disposeObject(obj); return; }
    const { wrap, midY, size } = fitModel(obj);
    scene.add(wrap); live.model = wrap;
    wrap.traverse((o) => { if (o.isMesh && !live.mesh) live.mesh = o; });
    camera.position.set(95, 80 + midY, 95); controls.target.set(0, midY, 0); controls.update();
    host.classList.add("ready"); host.querySelectorAll("svg").forEach((n) => n.remove());
    const tag = document.createElement("span"); tag.className = "p3d-dim"; tag.textContent = sizeLabel(size); host.appendChild(tag);
    kick(1500);
  } catch (e) { console.warn("3D card could not load:", e); host.classList.add("failed"); }
}
function snapshotOf(part) {
  const key = part.id + ":" + (part.jobId || part.demoKind || "") + ":" + UP.pref;
  if (snapCache.has(key)) return Promise.resolve(snapCache.get(key));
  snapChain = snapChain.then(async () => {
    if (!snapRig) snapRig = newStage(480, 300, true);
    const { scene, camera, renderer } = snapRig;
    const obj = await partModel(part), { wrap, midY } = fitModel(obj);
    scene.add(wrap); camera.position.set(95, 80 + midY, 95); camera.lookAt(0, midY, 0);
    renderer.render(scene, camera); const url = renderer.domElement.toDataURL("image/png");
    scene.remove(wrap); disposeObject(wrap); snapCache.set(key, url); return url;
  }).catch(() => null);
  return snapChain;
}
function mountCardViewers(c) {
  closeLiveCard();
  document.querySelectorAll("#threadInner .part-3d").forEach((host) => {
    const part = partOf(c, host.dataset["3d"]); if (!part) return;
    try {
      if (host.classList.contains("live")) startLiveCard(host, part).catch(() => host.classList.add("failed"));
      else snapshotOf(part).then((url) => { if (url && host.isConnected) { host.innerHTML = `<img src="${url}" alt="${esc(part.title)}">`; host.classList.add("ready"); } });
    } catch (e) { host.classList.add("failed"); }
  });
}

/* Change a value by hand: the new number goes in as a normal message, so the version history and the checks stay as they are. */
function editPhrase(key, v) {
  const k = key.replace(/_mm$/, ""), mm = /_mm$/.test(key) ? " mm" : "";
  if (/^thickness/.test(k)) return `Make it ${v} mm thick`;
  if (/^width/.test(k)) return `Make it ${v} mm wide`;
  if (/^height/.test(k)) return `Make it ${v} mm tall`;
  if (/^length/.test(k)) return `Make it ${v} mm long`;
  if (/^depth/.test(k)) return `Make it ${v} mm deep`;
  if (/hole_count$/.test(k)) return `${v} holes`;
  if (/^teeth/.test(k)) return `${v} teeth`;
  if (/^fillet/.test(k)) return `Use ${v} mm fillets`;
  if (/^floors$/.test(k)) return `Make it ${v} floors`;
  if (/pitch/.test(k)) return `Make the roof pitch ${v} degrees`;
  if (/bore/.test(k)) return `Make the bore ${v} mm`;
  if (/diameter/.test(k)) return `Make the diameter ${v} mm`;
  return `Set ${k.replace(/_/g, " ")} to ${v}${mm}`;
}
/* The rules-only Engine plan reads fixed phrases. Everything else needs a plan that reads any wording. */
const ENGINE_READABLE = /^(thickness|width|height|length|depth|teeth|fillet|diameter)|hole_count$|bore/;
const onEngine = () => String(S.model || "").startsWith("engine");
function editChip(chip) {
  if (chip.querySelector("input") || S.busy) return;
  const key = chip.dataset.editParam, old = chip.dataset.val, prev = chip.innerHTML;
  if (onEngine() && !ENGINE_READABLE.test(key.replace(/_mm$/, ""))) { toast("Switch to Basic or higher to change this value."); return; }
  const input = document.createElement("input");
  input.type = "number"; input.step = "any"; input.inputMode = "decimal"; input.value = old; input.className = "chip-input"; input.setAttribute("aria-label", "New value for " + key);
  chip.textContent = key.replace(/_mm$/, "").replace(/_/g, " ") + " "; chip.appendChild(input); input.focus(); input.select();
  let done = false;
  const finish = (go) => {
    if (done) return; done = true;
    const v = input.value.trim();
    if (go && v !== "" && Number(v) > 0 && Number(v) !== Number(old)) send(editPhrase(key, Number(v)));
    else chip.innerHTML = prev;
  };
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); finish(true); } else if (e.key === "Escape") finish(false); });
  input.addEventListener("blur", () => finish(true));
}
/* What the last edit changed, measured on the build. Rows the server marks worse are highlighted. */
function diffHtml(d) {
  if (!d) return "";
  const li = (cls, html) => `<li${cls ? ` class="${cls}"` : ""}>${html}</li>`;
  const rows = [];
  (d.spec || []).forEach((t) => rows.push(li("", esc(t))));
  (d.facts || []).forEach((r) => rows.push(li(r.direction ? "d-" + r.direction : "", `<b>${esc(r.label)}</b> ${esc(String(r.before))} to ${esc(String(r.after))}`)));
  (d.requirements || []).forEach((r) => rows.push(li(r.direction ? "d-" + r.direction : "", `<b>${esc(r.text)}</b> ${esc(String(r.before))} to ${esc(String(r.after))}`)));
  if (!rows.length) return "";
  const head = d.from_version && d.to_version ? `What changed, version ${d.from_version} to ${d.to_version}` : "What changed";
  return `<div class="edit-diff${d.worse ? " has-worse" : ""}"><div class="edit-diff-h">${esc(head)}</div><ul>${rows.join("")}</ul></div>`;
}
/* Guidance from the AI as tappable questions. A tap sends the question and the answer together. */
function choicesHtml(choices, m) {
  if (choices.length && choices[0].card) return choiceCardHtml(choices, m);
  /* q.say[i] is the exact message option i sends (a template's next steps); q.needs_ai[i] hides an option that the Engine
     plan cannot do. Without them an option sends "question option", as before. */
  return '<div class="choices">' + choices.map((q) => {
    const chips = q.options.map((o, i) => ({ o, i })).filter(({ i }) => !(q.needs_ai && q.needs_ai[i] && onEngine()));
    if (!chips.length) return "";
    return `<div class="choice-q"><p>${esc(q.question)}</p><div class="followups">` +
      chips.map(({ o, i }) => `<button class="chip" data-say="${esc(q.say && q.say[i] ? q.say[i] : q.question + " " + o)}">${esc(o)}</button>`).join("") + "</div></div>";
  }).join("") + "</div>";
}

/* The questions-before-building card: every question at once, pick any, add details, Build or Skip. Nothing is sent
   until Build or Skip, and the answers go as one message. Picks live on the message so a re-render keeps them. */
function choiceCardHtml(choices, m) {
  const sel = (m && m.cardSel) || {}, note = (m && m.cardNote) || "";
  return '<div class="choices choice-card">' + choices.map((q, qi) => `<div class="choice-q"><p>${esc(q.question)}</p><div class="followups">` +
    q.options.map((o) => `<button class="chip${sel[qi] === o ? " on" : ""}" data-card-chip="${qi}" data-q="${esc(q.question)}" data-o="${esc(o)}">${esc(o)}</button>`).join("") +
    "</div></div>").join("") +
    `<textarea class="card-note" rows="2" placeholder="Add details: sizes, materials, anything else" data-card-note>${esc(note)}</textarea>` +
    '<div class="card-actions"><button class="chip" data-card-skip>Skip, use defaults</button><button class="chip on" data-card-go>Build</button></div></div>';
}
function cardMsg(el) { const c = chat(), id = el.closest("[data-mid]"); return c && id ? c.messages.find((x) => String(x.id) === id.dataset.mid) : null; }
function cardToggle(btn) {
  const m = cardMsg(btn), qi = btn.dataset.cardChip; if (!m) return;
  m.cardSel = m.cardSel || {};
  const was = m.cardSel[qi] === btn.dataset.o;
  btn.closest(".choice-q").querySelectorAll(".chip").forEach((b) => b.classList.remove("on"));
  if (was) delete m.cardSel[qi]; else { m.cardSel[qi] = btn.dataset.o; btn.classList.add("on"); }
}
function cardAnswer(btn) {
  const card = btn.closest(".choice-card"), parts = [];
  card.querySelectorAll(".choice-q .chip.on").forEach((b) => parts.push(b.dataset.q + " " + b.dataset.o));
  const note = card.querySelector("[data-card-note]").value.trim();
  if (note) parts.push(note);
  return parts.length ? parts.join(". ") : "just build it";
}
function allowanceMsg() {
  const m = S.meter;
  if (m && (m.plan === "pro" || m.plan === "max")) {
    const d = m.resets_at ? new Date(m.resets_at) : null;
    return "You have used this week's AI allowance." + (m.standard_open ? " DeepSeek still works." : "") + (d && !isNaN(d) ? " It resets " + d.toLocaleDateString() + "." : "");
  }
  return "You have used all your credits. Upgrade to keep going.";
}
function outOfAllowance() { toast(allowanceMsg()); }
function needCreditsHtml() {
  const sub = !!S.meter && (S.meter.plan === "pro" || S.meter.plan === "max");
  return `<div class="need-credits"><b>${sub ? "AI allowance used" : "You have used all your credits"}</b><p>${esc(allowanceMsg())}</p><a class="btn btn-primary btn-sm" href="pricing.html">${sub ? "See plans" : "Upgrade to continue"}</a></div>`;
}
function scrollEnd(smooth) { const t = $("thread"); t.scrollTo({ top: t.scrollHeight, behavior: smooth ? "smooth" : "auto" }); }

/* working indicator */
let workTimer = 0;
function showWorking(steps, waitText) {
  const inner = $("threadInner");
  steps = steps || ["Reading your request", "Checking the dimensions", "Building the solid", "Preparing the preview"];
  waitText = waitText || "Still building. Detailed parts can take a minute or two.";
  const el = document.createElement("div"); el.className = "msg"; el.id = "working";
  el.innerHTML = ASSIST_AVA + '<div class="reply"><div class="working">' + steps.map((s, i) => `<div class="work-row ${i === 0 ? "live" : ""}" data-i="${i}"><span class="tick"></span><span>${s}</span></div>`).join("") + "</div></div>";
  inner.appendChild(el); scrollEnd(true);
  let i = 0;
  workTimer = setInterval(() => {
    const rows = el.querySelectorAll(".work-row");
    if (i < rows.length) { rows[i].className = "work-row done"; rows[i].querySelector(".tick").innerHTML = '<svg viewBox="0 0 12 12"><path d="M2 6.5l2.5 2.5L10 3.5"/></svg>'; }
    i++;
    if (i < rows.length) rows[i].className = "work-row live";
    else {
      clearInterval(workTimer);
      const more = document.createElement("div"); more.className = "work-row live";
      more.innerHTML = '<span class="tick"></span><span>' + esc(waitText) + '</span>';
      el.querySelector(".working").appendChild(more);
      setTimeout(() => { if (more.isConnected) more.lastChild.textContent = "This one is taking longer than usual. You can keep waiting."; }, 60000);
    }
  }, 1100);
}
function hideWorking() { clearInterval(workTimer); const w = $("working"); if (w) w.remove(); }

/* ============================================================ rendering: canvas */
function renderCanvas() {
  const c = chat(), part = c && S.activePartId ? partOf(c, S.activePartId) : null;
  $("cvTitle").textContent = part ? part.title : "Part viewer";
  const sel = $("cvVersion");
  if (part) {
    const vers = versionsOf(c, part);
    sel.hidden = vers.length < 2;
    sel.innerHTML = vers.map((p, i) => `<option value="${p.id}"${p.id === part.id ? " selected" : ""}>v${i + 1}</option>`).join("");
    $("cvPrev").hidden = $("cvNext").hidden = sel.hidden;
    $("cvPrev").disabled = sel.selectedIndex <= 0; $("cvNext").disabled = sel.selectedIndex >= vers.length - 1;
  } else { sel.hidden = true; $("cvPrev").hidden = $("cvNext").hidden = true; }
  if (S.tab === "chain") S.tab = "specs";
  document.querySelectorAll(".tab").forEach((t) => t.setAttribute("aria-selected", t.dataset.tab === S.tab ? "true" : "false"));
  const panel = $("panel");
  if (!part) { panel.innerHTML = '<div class="chat-empty">Build a part to see its specs and files here.</div>'; return; }
  if (S.tab === "specs") {
    let rows = `<div class="row"><span>part_type</span><span>${esc(part.partType)}</span></div>`;
    Object.entries(part.params).forEach(([k, v]) => { rows += `<div class="row"><span>${esc(k)}</span><span>${esc(v)}</span></div>`; });
    if (part.material) rows += `<div class="row"><span>material</span><span>${esc(part.material)}</span></div>`;
    let notes = "";
    if (part.notes && part.notes.length) notes = `<div class="note"><b>Notes on this part</b><ul>${part.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></div>`;
    const vers = versionsOf(c, part);
    const stateCard = Inspector.stateHtml(Inspector.engineeringState(part, { versionIndex: vers.findIndex((p) => p.id === part.id), versionCount: vers.length, processLabels: Object.fromEntries(CHECK_PROCESSES.map((p) => [p[0], p[1]])) }), esc);
    /* every kind of part goes through the Guided / Professional views; a vehicle plan sits above its assembly view */
    if (isCodegen(part)) { panel.innerHTML = stateCard + modeSpecsHtml(part, c) + requirementsHtml(part); codegenMount(part); return; }
    panel.innerHTML = stateCard + (isVehicle(part) ? vehicleBoxHtml(part) : "") + modeSpecsHtml(part, c) + requirementsHtml(part);
    if (isVehicle(part)) loadVehicleSummary(part);
  } else if (S.tab === "files" && isCodegen(part)) {
    panel.innerHTML = codegenFilesHtml();
  } else if (S.tab === "files") {
    const F = [["STEP", "step", "3D solid for CAD and CAM"], ["IGES", "iges", "3D solid, older systems"], ["DXF", "dxf", "2D cut layers for laser and CNC"], ["PDF", "pdf", "1:1 drawing"], ["GLB", "glb", "3D model for web viewers, AR and game engines"], ["3MF", "3mf", "3D model for slicers and print services"], ["URDF", "urdf", "Robot description (zip) for ROS and simulators"], ["STL", "stl", "Mesh for 3D printing"]];
    const lock = !part.paid;
    const banner = lock ? `<div class="note"><b>Free preview</b><p>You can look at this version and download the STL mesh for free. Press Generate to unlock the STEP, IGES, DXF, PDF, GLB and 3MF files. It is included in your plan, once for this version.</p><button class="btn btn-primary btn-sm" data-generate="${part.id}">Generate files</button></div>` : "";
    const rowsF = part.partType === "assembly" ? F.filter((r) => r[1] !== "urdf") : F;   // a URDF is one rigid link
    panel.innerHTML = banner + '<div class="files">' + rowsF.map(([n, f, d]) => {
      const locked = lock && f !== "stl";
      return `<div class="file${locked ? " locked" : ""}"><span class="ext">${n}</span><div class="what"><b>${n} file</b><span>${locked ? "Unlocks when you press Generate" : d}</span></div><button class="btn btn-ghost btn-sm" ${locked ? "disabled" : `data-dl="${f}"`}>${locked ? "Locked" : "Download"}</button></div>`;
    }).join("") + (isVehicle(part) ? vehicleFileRows(part, lock) : "") + (part.partType === "pcb_board" ? [["KICAD", "pcb:kicad", "KiCad project", "Open and edit in KiCad"], ["GERBER", "pcb:gerbers", "Gerber and drill files", "Send to a circuit board maker"], ["BOM", "pcb:bom", "Parts list", "CSV of every part"], ["POS", "pcb:pos", "Part positions", "For assembly machines"]].map(([n, f, t, d]) =>
      `<div class="file${lock ? " locked" : ""}"><span class="ext">${n}</span><div class="what"><b>${t}</b><span>${lock ? "Unlocks when you press Generate" : d}</span></div><button class="btn btn-ghost btn-sm" ${lock ? "disabled" : `data-dl="${f}"`}>${lock ? "Locked" : "Download"}</button></div>`).join("") : "") + "</div>" + (part.partType === "pcb_board" && !lock ? '<div class="note"><p>Board files are built when you download them and can take up to a minute. Gerber, drill and part-position files need KiCad on the server.</p></div>' : "") + (lock ? "" : checkCardHtml(part));
  }
}
/* ============================================================ code parts (written as code by the code builder)
   A part with partType "codegen" has no job. Its shape is a saved model on the code builder, rebuilt from slider values on
   demand, so the viewer, the sliders and the downloads call /codegen/{id}/... instead of /download/job/... */
function isCodegen(part) { return !!(part && part.partType === "codegen" && part.spec && part.spec.parameters && part.spec.parameters.codegen); }
function codegenRef(part) {
  const g = part.spec.parameters.codegen;
  const all = Object.assign({}, g.values || {}, part.cgValues || {}), values = {};
  for (const k of Object.keys(all)) {                 // only finite numbers go to the builder, a stray "" or null failed the request
    const n = typeof all[k] === "boolean" ? (all[k] ? 1 : 0) : (all[k] === "" || all[k] === null ? NaN : Number(all[k]));
    if (Number.isFinite(n)) values[k] = n;
  }
  return { id: g.id, values };
}
async function cgApi(path, body, wantBlob) {
  const r = await fetch(BASE + path, { method: "POST", headers: Object.assign({ "Content-Type": "application/json" }, Auth.authHeader()), body: JSON.stringify(body) });
  if (!r.ok) {
    let detail = null; try { detail = (await r.json()).detail; } catch (e) { /* not json */ }
    if (Array.isArray(detail)) {                      // a request the server refused to read: say which field and why
      detail = detail.map((d) => (d && d.msg ? ((Array.isArray(d.loc) ? d.loc.filter((x) => x !== "body").join(".") : "") + " " + d.msg).trim() : String(d))).join("; ");
    }
    throw new Error(typeof detail === "string" && detail ? detail : "The code builder could not do that (HTTP " + r.status + ").");
  }
  return wantBlob ? r.blob() : r.json();
}
const cgRebuilds = new Map(), cgBuffers = new Map();      // one rebuild and one mesh download per model and set of values
function cgKey(part) { const g = codegenRef(part); return g.id + ":" + JSON.stringify(g.values); }
function cgRemember(map, key, make) {
  if (!map.has(key)) {
    if (map.size >= 12) map.delete(map.keys().next().value);
    map.set(key, make().catch((e) => { map.delete(key); throw e; }));
  }
  return map.get(key);
}
function codegenRebuild(part) {
  const g = codegenRef(part);
  return cgRemember(cgRebuilds, cgKey(part), () => cgApi(`/codegen/${encodeURIComponent(g.id)}/rebuild`, { params: g.values }));
}
async function codegenStl(part) {
  const buf = await cgRemember(cgBuffers, cgKey(part), async () => {
    const data = await codegenRebuild(part);
    const r = await fetch(BASE + data.mesh_url, { headers: Auth.authHeader() });
    if (!r.ok) throw new Error("Could not load the mesh (HTTP " + r.status + ").");
    return r.arrayBuffer();
  });
  return buf.slice(0);
}
function codegenChips(part) {
  const f = part.facts || {}, size = Array.isArray(f.size_mm) ? f.size_mm.map((n) => +Number(n).toFixed(1)).join(" x ") + " mm" : "";
  return '<span class="spec-chip">written as code</span>' + (size ? `<span class="spec-chip">${esc(size)}</span>` : "");
}
function codegenFilesHtml() {
  const rows = [["STEP", "step", "3D solid for CAD and CAM"], ["STL", "stl", "Mesh for 3D printing"], ["ZIP", "package", "STEP, STL, the code, and credits for any library parts"]];
  return '<div class="note"><b>Already paid for</b><p>Writing the part covered these files. They are built from the code at the slider values you have now. To read or edit the code itself, open the <a href="codegen.html">code page</a>.</p></div><div class="files">' +
    rows.map(([n, f, d]) => `<div class="file"><span class="ext">${n}</span><div class="what"><b>${n} file</b><span>${d}</span></div><button class="btn btn-ghost btn-sm" data-cg-dl="${f}">Download</button></div>`).join("") +
    '</div><div class="fine" id="cgDlErr" role="alert"></div>';
}
function cgNiceStep(min, max, isInt) {
  if (isInt) return 1;
  const raw = (max - min) / 200 || 0.01, p = Math.pow(10, Math.floor(Math.log10(raw))), n = raw / p;
  return (n < 1.5 ? 1 : n < 3.5 ? 2 : n < 7.5 ? 5 : 10) * p;
}
const cgFmt = (v) => String(+Number(v).toFixed(3));
let cgTimer = null;
async function codegenMount(part) {
  if (!$("cgSliders")) return;
  try {
    const data = await codegenRebuild(part);
    const box = $("cgSliders");
    if (!box || S.activePartId !== part.id) return;
    const values = codegenRef(part).values, params = data.params || [];
    if (!params.length) { box.textContent = "This part has no adjustable values."; return; }
    box.innerHTML = params.map((p) => {
      const v = values[p.name] != null ? values[p.name] : p.default, unit = p.unit === "count" ? "" : (p.unit || "");
      return `<div style="margin:10px 0"><div style="display:flex;justify-content:space-between;gap:8px"><label for="cg_${esc(p.name)}">${esc(p.label || p.name)}</label><output id="cgo_${esc(p.name)}">${esc(cgFmt(v))} ${esc(unit)}</output></div>` +
        `<input type="range" style="width:100%" id="cg_${esc(p.name)}" data-cg-p="${esc(p.name)}" data-unit="${esc(unit)}" data-int="${p.int ? 1 : 0}" min="${p.min}" max="${p.max}" step="${cgNiceStep(p.min, p.max, p.int)}" value="${v}"></div>`;
    }).join("");
  } catch (e) { const b = $("cgSliders"); if (b) b.textContent = e.message || "Could not load the sliders."; }
}
async function codegenDownload(btn, part, kind) {
  const err = $("cgDlErr"); if (err) err.textContent = "";
  const old = btn.textContent; btn.disabled = true; btn.textContent = "Preparing...";
  try {
    const g = codegenRef(part);
    const blob = await cgApi(`/codegen/${encodeURIComponent(g.id)}/export`, { fmt: kind, params: g.values }, true);
    const name = String(part.title || "part").replace(/[^A-Za-z0-9._-]+/g, "_").slice(0, 40) || "part";
    await blobDownload(blob, name + "." + (kind === "package" ? "zip" : kind));
  } catch (e) { if (err) err.textContent = e.message; }
  finally { btn.disabled = false; btn.textContent = old; }
}
$("panel").addEventListener("input", (e) => {
  const el = e.target && e.target.closest ? e.target.closest("[data-cg-p]") : null; if (!el) return;
  const c = chat(), part = c && partOf(c, S.activePartId); if (!part || !isCodegen(part)) return;
  const v = el.dataset.int === "1" ? Math.round(+el.value) : +el.value;
  part.cgValues = Object.assign({}, part.cgValues || {}, { [el.dataset.cgP]: v });
  const out = $("cgo_" + el.dataset.cgP); if (out) out.textContent = cgFmt(v) + " " + el.dataset.unit;
  const pnl = $("panel");   // the Professional values table follows the slider
  if (pnl && pnl.querySelectorAll) pnl.querySelectorAll("[data-cg-val]").forEach((cell) => { if (cell.dataset.cgVal === el.dataset.cgP) cell.textContent = cgFmt(v); });
  clearTimeout(cgTimer);
  cgTimer = setTimeout(() => { stlCache.delete(part.id + ":" + (part.jobId || part.demoKind || "")); viewerShow(part); }, 280);
});

/* ============================================================ manufacturability check */
const CHECK_PROCESSES = [["cnc", "CNC", "CNC machining"], ["sheet_metal", "Sheet metal", "sheet metal"], ["injection_molding", "Molding", "injection molding"], ["fdm", "FDM print", "FDM 3D printing"], ["resin", "Resin print", "resin 3D printing"]];
const CHECK_TAG = { pass: ["OK", "ok"], warn: ["Review", "warn"], fail: ["Problem", "bad"], not_checked: ["Not checked", "nc"], info: ["Note", "info"] };
function reportHtml(r) {
  const rows = (r.checks || []).map((c) => {
    const [label, cls] = CHECK_TAG[c.status] || CHECK_TAG.info;
    const meta = c.measured ? `<small>${esc(c.measured)}${c.limit ? " · limit " + esc(c.limit) : ""}</small>` : "";
    return `<div class="chk"><span class="chk-tag ${cls}">${label}</span><div><b>${esc(c.title)}</b><p>${esc(c.detail)}</p>${meta}</div></div>`;
  }).join("");
  const notes = (r.assumptions || []).concat(r.disclaimer ? [r.disclaimer] : []).map((a) => `<p class="rnote">${esc(a)}</p>`).join("");
  return `<div class="report"><p class="rhead">${esc(r.headline || "")}</p>${rows}${notes}</div>`;
}
const NO_CHECK = new Set(["pcb_board", "building", "road_segment", "box_culvert", "retaining_wall"]);   // the server refuses these too
function checkCardHtml(part) {
  if (NO_CHECK.has(part.partType)) return "";
  if (part.partType === "assembly") return `<p class="rnote">The manufacturability check runs on single parts. Assemblies are not checked yet.</p>`;
  const cur = S.checkProc || "cnc", saved = part.checks || {};
  const label = (CHECK_PROCESSES.find((p) => p[0] === cur) || CHECK_PROCESSES[0])[2];
  const chips = CHECK_PROCESSES.map(([id, short]) => `<button class="chip${id === cur ? " on" : ""}" data-proc="${id}">${short}${saved[id] ? " · done" : ""}</button>`).join("");
  const cost = Number.isFinite(S.ai && S.ai.check_credits) ? S.ai.check_credits : 5;   // the server charges this once per version and process
  const body = saved[cur] ? reportHtml(saved[cur])
    : `<p>Checks this version against general rules for ${label}, such as wall thickness, corners, holes, draft or overhangs. It reads the part's mesh and dimensions. Guidance only, not a certified review.</p><button class="btn btn-primary btn-sm" data-check="${cur}">Run check · ${cost} credits</button>`;
  return `<div class="check-card"><div class="kick">Manufacturability check</div><div class="followups">${chips}</div>${body}</div>`;
}
function demoReport(process) {
  return { process, process_label: process, headline: "0 problems, 1 to review, 2 passed, 1 not checked.", disclaimer: "Demo data, not a real check.",
    checks: [{ id: "closed", title: "Mesh is closed", status: "pass", detail: "Every edge is shared by two triangles." },
             { id: "walls", title: "Thin walls", status: "warn", detail: "Some spots are thinner than the general minimum.", measured: "thinnest 0.7 mm", limit: "0.8 mm" },
             { id: "holes", title: "Hole depth to diameter", status: "pass", detail: "A standard drill reaches this depth." },
             { id: "access", title: "Tool access, setups and tolerances", status: "not_checked", detail: "These need a machining plan." }] };
}
async function runCheck(btn, part, proc) {
  const c = chat();
  if (!c || S.checking) return;
  S.checking = true; const label = btn.textContent; btn.disabled = true; btn.textContent = "Checking";
  try {
    const r = await Backend.check(c, part, proc);
    if (r.authExpired) { toast("Your session expired. Sign in again."); return; }
    if (r.needCredits) { outOfAllowance(); return; }
    if (r.error) { toast(r.error); return; }
    part.checks = part.checks || {}; part.checks[proc] = r.report; save();
    if (r.balance != null) setBalance(r.balance); else refreshBalance();
    toast(r.charged ? "Check done." : "Check opened.");
    renderCanvas();
  } catch (err) { toast(err.message || "Could not run the check."); }
  finally { S.checking = false; if (btn.isConnected) { btn.disabled = false; btn.textContent = label; } }
}

/* Assemblies: the parts list, what the overlap and floating-part checks found, and the mass. */
function assemblyChips(part) {
  const a = (part.facts && part.facts.assembly) || {}, bom = a.bom || {}, mp = a.mass_properties || {};
  const chips = [`${bom.part_count || 0} parts`];
  if (mp.complete) chips.push(`${mp.mass_g} g`);
  const inter = (a.interferences || []).length, groups = (a.disconnected_groups || []).length;
  chips.push(inter ? `${inter} overlap${inter === 1 ? "" : "s"}` : groups ? "floating parts" : "no overlaps");
  return chips.map((c) => `<span class="spec-chip">${esc(c)}</span>`).join("");
}
/* A vehicle is an assembly whose saved parameters carry the vehicle spec it was planned from. */
function isVehicle(part) { return part.partType === "assembly" && !!(part.spec && part.spec.parameters && part.spec.parameters.vehicle); }
/* "32 parts." for a finished vehicle. While it is built in steps: which step is showing and how much of it, so a partial
   model is never mistaken for the whole. */
function stepNoteHtml(part, s) {
  const prm = (part.spec && part.spec.parameters) || {}, st = prm.stage, shown = Array.isArray(prm.parts) ? prm.parts.length : null;
  if (st && Number.isInteger(st.shown) && Number.isInteger(st.of) && st.shown < st.of)
    return `<b>Step ${esc(st.shown)} of ${esc(st.of)}</b>: showing ${shown === null ? "part" : esc(shown)} of ${esc(s.parts)} parts. Say <i>finish</i> to add the rest. `;
  return `${esc(s.parts)} parts. `;
}
function vehicleBoxHtml(part) {
  const s = part.vehicleSummary;
  if (s === undefined) return `<div class="note" id="vehBox" data-veh-part="${esc(part.id)}"><b>Vehicle plan</b><p>Loading the plan...</p></div>`;
  if (!s) return `<div class="note" id="vehBox"><b>Vehicle plan</b><p>I could not load this plan's details.</p></div>`;
  const sizes = (s.sizes || []).map((z) => `<span class="spec-chip editable" role="button" tabindex="0" data-fill="Make the ${esc(z.label)} " title="Tap, then type the new size">${esc(z.label)} ${esc(+(+z.value).toFixed(1))}</span>`).join("");
  const groups = Object.keys(s.groups || {}).map((g) => `<span class="spec-chip">${esc(g)} ${esc(s.groups[g])}</span>`).join("");
  const checks = (s.checks || []).map((c) => `<li class="${c.status === "pass" ? "ok" : "bad"}"><b>${esc(c.name.replace(/_/g, " "))}</b>${c.detail ? ": " + esc(c.detail) : ""}</li>`).join("");
  return `<div class="note" id="vehBox"><b>Vehicle plan: ${esc(String(s.name || "").replace(/_/g, " "))}</b>` +
    `<p>${stepNoteHtml(part, s)}Tap a size to change it, or just tell me what to change.</p><div class="part-specs">${sizes}</div><div class="part-specs">${groups}</div>` +
    (checks ? `<ul class="asm-find">${checks}</ul>` : "") +
    (s.external && s.external.length ? `<p>Downloaded parts added at Generate: ${s.external.map(esc).join(", ")}.</p>` : "") +
    `<p class="fine">Concept layout. Parts that share a bore are meant to touch, so the overlap list below is expected for shafts and wheels. Not load-rated or checked for safety.${s.notes ? " " + esc(String(s.notes).slice(0, 240)) : ""}</p></div>`;
}
async function loadVehicleSummary(part) {
  const c = chat(); if (!c || !c.remote || part.vehicleSummary !== undefined) return;
  const r = await api("GET", `/chats/${c.id}/parts/${part.id}/vehicle`, null, 20000);
  part.vehicleSummary = r.ok ? r.data : null;
  const box = $("vehBox"); if (box && box.dataset.vehPart === part.id) box.outerHTML = vehicleBoxHtml(part);
}
async function openExploded(part, group) {
  const c = chat(); if (!c) return;
  const r = await api("GET", `/chats/${c.id}/parts/${part.id}/vehicle/exploded` + (group ? `?group=${encodeURIComponent(group)}` : ""), null, 60000);
  if (!r.ok) { toast(r.authExpired ? "Your session expired. Sign in again." : r.detail || "Could not build the exploded view."); return; }
  closeSide(); $("asmView").hidden = true; $("toolTitle").textContent = "Exploded view";
  const f = $("toolFrame"); $("toolView").hidden = false;
  const send = () => f.contentWindow && f.contentWindow.postMessage({ type: "nitocad-exploded", data: r.data.viewer, warnings: r.data.warnings || [] }, location.origin);
  f.onload = send; f.src = "exploded.html?embed=1";
}
async function downloadVehiclePackage(part) {
  const c = chat(); const s = Auth.getSession(); if (!c || !s) throw new Error("Your session expired. Sign in again.");
  const r = await fetch(`${BASE}/chats/${c.id}/parts/${part.id}/vehicle/package`, { headers: Auth.authHeader() });
  if (!r.ok) { const e = await r.json().catch(() => ({})); throw new Error(errText(e.detail) || "Package failed (HTTP " + r.status + ")."); }
  await blobDownload(await r.blob(), (part.title || "vehicle").replace(/\s+/g, "_") + "_package.zip");
}
function vehicleFileRows(part, lock) {
  return `<div class="file"><span class="ext">3D</span><div class="what"><b>Exploded view</b><span>Pull the parts apart and watch the assembly order. Free.</span></div><button class="btn btn-ghost btn-sm" data-veh-exploded="${esc(part.id)}">Open</button></div>` +
    `<div class="file${lock ? " locked" : ""}"><span class="ext">ZIP</span><div class="what"><b>Vehicle package</b><span>${lock ? "Unlocks when you press Generate" : "Folders, parts list with hashes, sizes, checks and notices"}</span></div><button class="btn btn-ghost btn-sm" ${lock ? "disabled" : `data-veh-package="${esc(part.id)}"`}>${lock ? "Locked" : "Download"}</button></div>`;
}
/* Requirements: said once in the chat ("must fit in 100 x 80 x 60 mm"), re-checked on every version. */
function requirementsHtml(part) {
  if (DEMO) return "";
  const rows = (part.reqResults || []).map((r) => {
    const label = { pass: "Meets", fail: "Breaks", unknown: "Not measured" }[r.status] || r.status;
    return `<div class="req ${esc(r.status)}"><div><b>${esc(r.text)}</b><span>${esc(label)}${r.detail ? " · " + esc(r.detail) : ""}</span></div>` +
      `<button type="button" class="req-x" data-req-remove="${esc(r.id)}" aria-label="Remove requirement">\u00d7</button></div>`;
  }).join("");
  return `<div class="reqs"><h4>Requirements</h4>${rows || '<p class="req-none">None yet. Add one and every version is checked against it.</p>'}` +
    `<div class="req-add"><input id="reqInput" type="text" maxlength="300" placeholder="e.g. must fit in 100 x 80 x 60 mm" aria-label="Add a requirement"><button type="button" class="btn btn-ghost btn-sm" data-req-add>Add</button></div></div>`;
}
async function changeRequirements(c, action) {
  const r = await action();
  if (r.authExpired) { Auth.clearSession(); route(); return; }
  if (!r.ok) { toast(r.detail || "Could not change the requirement."); return; }
  c.loaded = false; await loadChat(c); renderCanvas();
}
/* Press Generate: pay once for this version and unlock its full files. */
async function generateFiles(btn, partId) {
  const c = chat(), part = c && partOf(c, partId);
  if (!part || part.paid || S.generating) return;
  S.generating = true; const label = btn.textContent; btn.disabled = true; btn.textContent = "Generating";
  try {
    const r = await Backend.generate(c, part);
    if (r.authExpired) { toast("Your session expired. Sign in again."); return; }
    if (r.needCredits) { outOfAllowance(); return; }
    if (r.error) { toast(r.error); return; }
    part.paid = true; save();
    if (r.balance != null) setBalance(r.balance); else refreshBalance();
    toast("Files unlocked.");
    renderThread(); renderCanvas();
  } catch (err) { toast(err.message || "Could not generate the files."); }
  finally { S.generating = false; if (btn.isConnected) { btn.disabled = false; btn.textContent = label; } }
}
function openCanvas(partId, tab) {
  const c = chat(); if (!c) return;
  if (partId) S.activePartId = partId;
  if (tab) S.tab = tab;
  $("app").classList.add("canvas-open");
  renderCanvas();
  const part = partOf(c, S.activePartId);
  viewerShow(part);
  if (innerWidth <= 1180) $("scrim").classList.add("on");
}
function closeCanvas() { $("app").classList.remove("canvas-open"); $("scrim").classList.remove("on"); }

/* ============================================================ sending */
/* A build can finish on the server after the browser gave up waiting (timeout, dropped connection, a proxy 502/504,
   or a 409 because the last turn is still running). Instead of leaving an error in the chat, watch the saved chat
   until the finished turn shows up, then show it. Returns the same shape send() builds replies from, or null. */
const sleepMs = (ms) => new Promise((r) => setTimeout(r, ms));
/* The reply fields the chat needs, from a finished turn (/messages, or a finished background job). */
function turnOut(d) {
  return {
    reply: d.assistant_message.content, part: d.part ? fromServerPart(d.part) : null,
    needCredits: !!d.needs_credits, balance: d.balance,
    choices: (d.assistant_message.meta && d.assistant_message.meta.choices) || [],
    diff: d.diff || (d.assistant_message.meta && d.assistant_message.meta.diff) || null,
    requirements: d.requirements || [], newRequirements: d.new_requirements || []
  };
}
const fmtElapsed = (s) => s < 60 ? `${s}s` : `${Math.floor(s / 60)} min ${s % 60}s`;
const TICK = '<svg viewBox="0 0 12 12"><path d="M2 6.5l2.5 2.5L10 3.5"/></svg>';
/* Progress for a background build: the steps the server has reached, how long it has run, and a Cancel button. */
function showJobWorking(job) {
  hideWorking();
  const el = document.createElement("div"); el.className = "msg"; el.id = "working";
  el.innerHTML = ASSIST_AVA + '<div class="reply"><div class="working job"><div class="job-rows"></div>' +
    '<div class="job-note">This build runs on the server. You can close this page and come back later. It will be here when it is done.</div>' +
    '<div class="job-foot"><span class="job-time"></span><button class="chip job-cancel" type="button">Cancel build</button></div></div></div>';
  $("threadInner").appendChild(el); scrollEnd(true);
  el.querySelector(".job-cancel").onclick = async (e) => { e.target.disabled = true; e.target.textContent = "Cancelling..."; await api("POST", `/jobs/${job.id}/cancel`, null, 20000); };
  updateJobWorking(job);
}
function updateJobWorking(job) {
  const el = $("working"); if (!el || !el.querySelector(".job-rows")) return;
  const steps = (job.steps && job.steps.length) ? job.steps.slice(-8) : [{ label: job.status === "queued" ? "Waiting for a free worker" : "Starting" }];
  el.querySelector(".job-rows").innerHTML = steps.map((st, i) => {
    const live = i === steps.length - 1;
    return `<div class="work-row ${live ? "live" : "done"}"><span class="tick">${live ? "" : TICK}</span><span>${esc(st.label)}${st.detail ? ` <small>${esc(st.detail)}</small>` : ""}</span></div>`;
  }).join("");
  el.querySelector(".job-time").textContent = "Running for " + fmtElapsed(job.elapsed_s || 0);
}
/* Follow a background build until it ends. Returns the same shape as a normal reply. No overall time limit here: the
   server stops a job that runs too long. A dropped connection is retried; only a long run of failures gives up, and the
   build keeps going on the server either way. */
async function followJob(c, job) {
  showJobWorking(job);
  let fails = 0;
  for (let i = 0; ; i++) {
    await sleepMs(i < 15 ? 2000 : 5000);
    const r = await api("GET", `/jobs/${job.id}`, null, 20000);
    if (r.authExpired) return { authExpired: true };
    if (!r.ok) {
      if (r.status === 404) return { reply: "That build is no longer on the server. Send your message again.", error: true };
      if (++fails >= 12) return { reply: "I lost the connection. The build keeps running on the server. Open this chat again in a minute to see it.", error: false };
      continue;
    }
    fails = 0;
    const d = r.data, j = d.job || {};
    updateJobWorking(j);
    if (j.status === "done") return d.assistant_message ? turnOut(d) : { reply: "Done. Reopen this chat to see it.", error: false };
    if (j.status === "failed") return { reply: j.error || "The build failed. Nothing was charged.", error: true, status: 0 };
    if (j.status === "cancelled") return { reply: j.error || "Cancelled.", error: false };
  }
}
/* Rejoin a build that was still running when this chat was opened (the page was closed or reloaded meanwhile). */
async function resumeJob(c, job) {
  if (S.busy || !job) return;
  S.busy = true; syncSend();
  const out = await followJob(c, job);
  c.activeJob = null;
  await applyOut(c, out, null, false);
}
async function recoverTurn(c, knownCount) {
  if (DEMO || !c.remote) return null;
  const row = document.querySelector("#working .work-row.live:last-child span:last-child") || document.querySelector("#working .work-row:last-child span:last-child");
  if (row) row.textContent = "Checking whether the build finished...";
  for (let i = 0; i < 30; i++) {
    await sleepMs(i < 3 ? 2500 : 5000);
    const r = await api("GET", `/chats/${c.id}`, null, 20000);
    if (r.authExpired) return { authExpired: true };
    if (!r.ok) continue;
    const msgs = r.data.messages || [];
    const last = msgs[msgs.length - 1];
    if (msgs.length > knownCount && last && last.role === "assistant") {
      const fresh = fromServerChat(r.data);
      return { recovered: fresh };
    }
  }
  return null;
}

/* ============================================================ ask before building
   A vague request ("I want to build a car", "a bridge", "Tesla") is not built straight away. The first message of a chat gets
   a short set of questions for its field, shown with the questions card (pick any, add details, Build or Skip). The original
   request is kept in c.pendingBrief and sent to the server together with the answers, so nothing is lost. This works in every
   field; the question sets below only decide which questions are asked. */
const INTAKE_FIELDS = [
  ["vehicle", /\b(car|cars|truck|van|bus|suv|sedan|coupe|motorbike|motorcycle|bike|scooter|vehicle|tesla|toyota|honda|ford|bmw|audi|mercedes|ferrari|porsche|lamborghini|tractor|trailer|kart)\b/i, [
    ["How much of it do you want?", ["Whole body, shape only", "Chassis or frame", "Wheels and brakes", "Engine or drivetrain", "Interior"]],
    ["What size?", ["Real size (1:1)", "Scale model 1:10", "Scale model 1:24", "Not sure"]],
    ["How detailed?", ["Simple shape", "Detailed outside", "Main parts inside too"]]]],
  ["aero", /\b(aircraft|airplane|plane|jet|wing|fuselage|rocket|satellite|cubesat|drone|uav|helicopter|propeller|turbine blade|nozzle)\b/i, [
    ["What do you want built?", ["One part (wing, bracket, fitting)", "A whole airframe, shape only", "An assembly of parts"]],
    ["What size?", ["Real size", "Scale model", "Not sure"]],
    ["What is it made of?", ["Aluminum", "Composite", "Titanium", "Printed plastic", "Not sure"]]]],
  ["civil", /\b(house|building|bridge|wall|tunnel|dam|road|tower|beam|column|foundation|slab|staircase|stairs|roof|warehouse|shed|retaining)\b/i, [
    ["What do you need?", ["Structure shape only", "Structure with reinforcement", "A single element (beam, slab, wall)"]],
    ["Which units?", ["Metres", "Millimetres", "Feet and inches"]],
    ["What is it made of?", ["Reinforced concrete", "Steel", "Timber", "Masonry", "Not sure"]]]],
  ["electronics", /\b(pcb|circuit|board|arduino|raspberry|sensor|enclosure|housing|battery pack|esp32|led)\b/i, [
    ["What do you need?", ["An enclosure for a board", "A board layout", "A mount or bracket for parts"]],
    ["How will it be made?", ["3D printed", "CNC machined", "Injection molded", "Sheet metal"]],
    ["Does it need openings?", ["USB or power port", "Vents", "Screen or buttons", "None"]]]],
  ["mechanical", /\b(gear|shaft|bracket|bolt|nut|screw|bearing|pulley|spring|flange|pipe|valve|pump|piston|cam|lever|hinge|mount|clamp|adapter|coupling|housing|motor|engine|machine)\b/i, [
    ["How will it be made?", ["CNC machined", "3D printed", "Sheet metal", "Cast or molded", "Not sure"]],
    ["What is it made of?", ["Aluminum", "Steel", "Stainless steel", "Plastic", "Not sure"]],
    ["What matters most?", ["Strength", "Low weight", "Low cost", "Easy to make"]]]]
];
const INTAKE_GENERIC = [
  ["What is it for?", ["Real product", "Prototype", "School or learning", "Just exploring"]],
  ["How will it be made?", ["3D printed", "CNC machined", "Sheet metal", "Not sure"]],
  ["What size?", ["Small (hand sized)", "Medium (desk sized)", "Large (room sized or bigger)", "I will give exact sizes"]]];
function isSpecific(text) {
  const t = String(text || "");
  if (/^\s*just build it/i.test(t)) return true;
  const unit = (t.match(/\d+(?:\.\d+)?\s*(?:mm|cm|m|metres?|meters?|in|inch(?:es)?|ft|feet|teeth|holes?|bolts?|deg|degrees|kg|[x×])\b/gi) || []).length + (t.match(/\d+\s*[x×]\s*\d+/g) || []).length;
  const bare = (t.match(/\d+(?:\.\d+)?/g) || []).length;
  return unit >= 2 || bare >= 3;
}
function intakeFor(text, c) {
  if (!text || c.messages.some((m) => m.role === "assistant")) return null;   // only the first turn of a chat
  if (isSpecific(text)) return null;
  const hit = INTAKE_FIELDS.find(([, re]) => re.test(text));
  const qs = (hit ? hit[2] : INTAKE_GENERIC).map(([question, options]) => ({ question, options, card: true }));
  const named = hit && hit[0] === "vehicle" ? " If it is a specific model, tell me which one and the year, and any sizes you already know." : " Add any sizes you already know.";
  return { reply: "Before I build anything, a few quick questions so I do not guess. Pick any that apply, add details below, then press Build." + named + " If you would rather I choose sensible defaults, press Skip.", choices: qs };
}
function describeFileReply(k, name) {
  const dims = (k.dims || []).filter((d) => d.value_mm != null);
  let t = `I received ${name}.`;
  if (k.description) t += " " + k.description;
  else if (k.summary) t += " " + k.summary;
  else t += " I have not built anything from it.";
  if (dims.length) t += " I read these sizes from it: " + dims.map((d) => `${d.label} ${num2(d.value_mm)} mm`).join(", ") + ". Please tell me if any are wrong.";
  else t += " I could not find any sizes in it. What are the overall length, width and height, in mm?";
  t += " What would you like me to do with it?";
  return t;
}

async function send(text, templateId, importId) {
  text = (text || "").trim();
  if (!text || S.busy) return;
  let c = chat();
  if (!c) { c = newChat(); S.activeId = c.id; }
  if (!templateId && !importId) {
    const ask = intakeFor(text, c);
    if (ask) {   // too vague to build: ask first, remember the request
      c.messages.push({ id: uid(), role: "user", text });
      c.pendingBrief = text;
      if (c.title === "New design") c.title = text.length > 44 ? text.slice(0, 42).trim() + "..." : text;
      c.messages.push({ id: uid(), role: "assistant", text: ask.reply, choices: ask.choices });
      c.updatedAt = Date.now(); $("input").value = ""; autosize(); save(); renderThread(); renderSide(); $("chatTitle").textContent = c.title; scrollEnd(true); syncSend();
      return;
    }
  }
  let outgoing = text;
  if (c.pendingBrief && !templateId && !importId) {
    outgoing = /^\s*just build it/i.test(text) ? c.pendingBrief + "\n\nUse sensible defaults for anything I did not say." : c.pendingBrief + "\n\nMy answers: " + text;
    c.pendingBrief = null;
  }
  c.messages.push({ id: uid(), role: "user", text });
  if (c.title === "New design") c.title = text.length > 44 ? text.slice(0, 42).trim() + "..." : text;
  c.updatedAt = Date.now();
  if (!templateId && !importId) { $("input").value = ""; autosize(); }
  S.busy = true; syncSend(); renderThread(); renderSide(); $("chatTitle").textContent = c.title; scrollEnd(false); showWorking();
  let out;
  try {
    if (!DEMO && !c.remote) {   // the first message creates the chat on the server
      const created = await api("POST", "/chats", {});
      if (created.authExpired) { out = { authExpired: true }; }
      else if (!created.ok) { out = { reply: created.detail || "I could not start a new chat. Please try again.", error: true }; }
      else { c.id = created.data.id; c.remote = true; S.activeId = c.id; }
    }
    if (!out) out = importId ? await Backend.startImport({ chat: c, importId }) : templateId ? await Backend.applyTemplate({ chat: c, id: templateId, text }) : await Backend.send({ chat: c, text: outgoing });
  } catch (e) { out = { reply: "Something went wrong on my side. Please try again.", error: true }; }
  if (out.error && c.remote && [0, 409, 502, 503, 504].includes(out.status)) {
    const known = c.messages.length - 1;   // server messages before this one; the failed user message is the last local entry
    const back = await recoverTurn(c, known);
    if (back && back.recovered) {
      hideWorking(); S.busy = false;
      Object.assign(c, back.recovered); S.activeId = c.id;
      const lp = lastPart(c); if (lp) S.activePartId = lp.id;
      c.updatedAt = Date.now(); save(); refreshAi(); renderThread(); renderSide(); scrollEnd(true);
      if (lp) { openCanvas(lp.id, "specs"); if (innerWidth <= 1180) closeCanvas(); }
      syncSend();
      return;
    }
    if (back && back.authExpired) out = back;
  }
  await applyOut(c, out, text, true);
}

/* Show a finished turn in the chat. `text` is the message that was sent (null when rejoining a build); `popOnExpire`
   removes that message again if the sign-in ran out. */
async function applyOut(c, out, text, popOnExpire) {
  hideWorking(); S.busy = false;
  if (out.authExpired) { Auth.clearSession(); if (popOnExpire) c.messages.pop(); toast("Your session expired. Sign in again."); save(); route(); return; }
  const msg = { id: uid(), role: "assistant", text: out.reply || "" };
  if (out.error && text) msg.retry = text;
  if (out.needCredits) msg.needCredits = true;
  if (out.choices && out.choices.length) msg.choices = out.choices;
  if (out.diff) msg.diff = out.diff;
  if (out.part) { c.parts[out.part.id] = out.part; msg.partId = out.part.id; S.activePartId = out.part.id; out.part.reqResults = out.requirements || []; }
  else if (out.requirements && out.requirements.length) { const lp = lastPart(c); if (lp) lp.reqResults = out.requirements; }
  if (out.newRequirements && out.newRequirements.length) c.requirements = [...(c.requirements || []), ...out.newRequirements];
  c.messages.push(msg); c.updatedAt = Date.now(); save();
  if (out.balance != null) setBalance(out.balance);
  refreshAi();
  renderThread(); renderSide(); scrollEnd(true);
  if (out.part) { openCanvas(out.part.id, "specs"); if (innerWidth <= 1180) closeCanvas(); }
  syncSend();
}


/* ============================================================ attached files */
/* Mesh files (STL, OBJ, GLB, 3MF) open right here in the browser and are never uploaded.
   STEP, IGES, BREP, PDF and images go to POST /files/analyze, which reads them for free and
   hands back sizes and a plain description. Nothing is built until the person sends a message,
   so a misread number is caught by a human. File cards live in this browser session only. */
const MAX_UPLOAD_MB = 15;
const MESH_EXT = new Set(["stl", "obj", "glb", "gltf", "3mf"]);
const SERVER_EXT = new Set(["step", "stp", "iges", "igs", "brep", "pdf", "png", "jpg", "jpeg", "webp",
  /* 2D drawings and electronics */
  "dxf", "svg", "kicad_pcb", "zip", "gbr", "ger", "gtl", "gbl", "gts", "gbs", "gto", "gbo", "gtp", "gbp", "gko", "gm1", "gm2", "gml", "g1", "g2", "g3", "g4", "drl", "xln", "exc"]);
const extOf = (n) => (String(n).split(".").pop() || "").toLowerCase();
const fmtBytes = (n) => n < 1048576 ? Math.max(1, Math.round(n / 1024)) + " KB" : (n / 1048576).toFixed(1) + " MB";
const num2 = (v) => String(Math.round(v * 100) / 100);
const fileStore = {};   /* message id -> { buffer?: ArrayBuffer, file?: File, description?: string } */
const fileMat = () => materialFor("");   // machined metal, not a flat colour

function stlObject(buf) {
  const geo = new STLLoader().parse(buf); geo.computeVertexNormals(); geo.center(); geo.rotateX(-Math.PI / 2);
  return new THREE.Mesh(geo, fileMat());
}
async function meshObject(file) {
  const ext = extOf(file.name), buf = await file.arrayBuffer();
  if (ext === "stl") return { obj: stlObject(buf), buf };
  let obj;
  if (ext === "obj") { const { OBJLoader } = await import("three/addons/loaders/OBJLoader.js"); obj = new OBJLoader().parse(new TextDecoder().decode(buf)); obj.traverse((o) => { if (o.isMesh) o.material = fileMat(); }); }
  else if (ext === "glb" || ext === "gltf") { const { GLTFLoader } = await import("three/addons/loaders/GLTFLoader.js"); const g = await new GLTFLoader().parseAsync(ext === "gltf" ? new TextDecoder().decode(buf) : buf, ""); obj = g.scene; }
  else { const { ThreeMFLoader } = await import("three/addons/loaders/3MFLoader.js"); obj = new ThreeMFLoader().parse(buf); }
  return { obj, buf };
}
function showInViewer(obj, title, native = "z") {
  $("app").classList.add("canvas-open"); S.activePartId = null; renderCanvas();
  $("cvTitle").textContent = title; $("cvEmpty").hidden = true;
  viewerInit(); viewerFit(); if (!V.running) { V.running = true; viewerLoop(); }
  V.token++;
  const pivot = new THREE.Group(); pivot.add(obj);
  V.fileCtx = { pivot, native, up: native }; syncUp(native); pivot.rotation.x = 0;
  viewerPlace(pivot);
  if (innerWidth <= 1180) $("scrim").classList.add("on");
}
function b64ToBuf(b64) { const bin = atob(b64), u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return u.buffer; }

function fileCardFromServer(file, r) {
  const a = r.analysis || {}, card = { name: r.filename || file.name, kind: r.kind, size: fmtBytes(r.size_bytes || file.size), rows: [], dims: [], features: [], missing: [], notes: [], warnings: r.warnings || [], description: r.description || "", text: "", numbers: [], mesh: !!r.stl_base64 };
  if (a.bbox_mm) {
    card.rows.push(["Overall size", `${num2(a.bbox_mm.x)} x ${num2(a.bbox_mm.y)} x ${num2(a.bbox_mm.z)} mm`]);
    if (a.volume_mm3 != null) card.rows.push(["Volume", `${Math.round(a.volume_mm3).toLocaleString("en-US")} mm3`]);
    card.rows.push(["Solids / faces", `${a.solids} / ${a.faces}`]);
    (a.round_holes || []).forEach((h) => card.rows.push(["Round hole", `${h.count} x ${num2(h.diameter_mm)} mm diameter`]));
    (a.round_bosses || []).forEach((h) => card.rows.push(["Round boss or shaft", `${h.count} x ${num2(h.diameter_mm)} mm diameter`]));
  }
  const v = a.vision;
  if (v) {
    card.summary = v.summary; card.guess = v.part_type_guess;
    card.dims = v.dimensions || []; card.features = v.features || []; card.missing = v.missing || []; card.notes = v.notes || [];
  }
  if (a.text_excerpt) card.text = a.text_excerpt;
  if (a.numbers_found) card.numbers = a.numbers_found;
  // Flat shapes (DXF, SVG, traced pictures) have no bounding box block, so their rows come from the server's own card.
  if (!card.rows.length && r.card && Array.isArray(r.card.rows)) card.rows = r.card.rows.filter((x) => Array.isArray(x) && x.length === 2);
  if (r.card && typeof r.card.preview_svg === "string" && r.card.preview_svg.startsWith("<svg")) card.previewSvg = r.card.preview_svg;
  if (r.import_id && r.card && r.card.editable) card.importId = r.import_id;   // a file the server kept, so it can be opened as a part
  if (a.trace && typeof a.trace === "object") card.trace = a.trace;             // how a picture was traced (mode, size source)
  card.kindRaw = String(r.kind || "").toLowerCase();
  return card;
}
/* A picture has no scale, so the person can give a real size and trace it again (free, no AI). PDFs can ask for page 1 to be traced. */
function traceControlsHtml(m, k) {
  if (k.error || !fileStore[m.id] || !fileStore[m.id].file) return "";
  const pdf = k.kindRaw === "pdf", t = k.trace || {};
  const mode = t.mode === "silhouette" ? "silhouette" : t.mode === "outline" ? "outline" : "auto";
  let h = `<div class="fc-trace-form" data-ftform="${m.id}"><div class="fc-h">${pdf ? "Trace page 1 of this PDF as a flat part" : "Set the real size and trace again"}</div><div class="fc-trace-row">`;
  h += `<select data-ft="kind" aria-label="What the number is"><option value="overall_width_mm">Width (mm)</option><option value="overall_height_mm">Height (mm)</option><option value="scale_mm_per_px">mm per pixel</option></select>`;
  h += `<input data-ft="size" type="number" min="0" step="any" inputmode="decimal" placeholder="${pdf ? "optional" : "e.g. 150"}" aria-label="Real size">`;
  h += `<select data-ft="mode" aria-label="Trace as"><option value="auto"${mode === "auto" ? " selected" : ""}>Auto</option><option value="silhouette"${mode === "silhouette" ? " selected" : ""}>Filled shape</option><option value="outline"${mode === "outline" ? " selected" : ""}>Line drawing</option></select>`;
  h += `</div><label class="fc-trace-check"><input data-ft="largest" type="checkbox"> Keep only the biggest shape (title blocks, several views)</label>`;
  h += `<div class="fc-actions"><button class="btn btn-ghost btn-sm" data-fretrace="${m.id}">${pdf ? "Trace page 1" : "Trace again"}</button></div></div>`;
  return h;
}
async function retraceFile(id, formEl) {
  const f = fileStore[id]; if (!f || !f.file || S.busy) return;
  const c = chat(); const msg = c && c.messages.find((x) => x.id === id); if (!msg) return;
  const q = (n) => formEl.querySelector(`[data-ft="${n}"]`);
  const fd = new FormData(); fd.append("file", f.file, f.file.name);
  const size = parseFloat(q("size").value);
  if (q("size").value && (!(size > 0) || size > 1e6)) { toast("Enter a size above 0."); return; }
  if (size > 0) fd.append(q("kind").value, String(size));
  fd.append("trace_mode", q("mode").value);
  if (q("largest").checked) fd.append("largest_only", "true");
  if (msg.fileCard && msg.fileCard.kindRaw === "pdf") fd.append("trace_pdf", "true");
  S.busy = true; showWorking();
  let res, data = null;
  try { res = await fetch(`${BASE}/files/analyze`, { method: "POST", headers: Auth.authHeader(), body: fd }); data = await res.json(); }
  catch (e) { /* handled below */ }
  hideWorking(); S.busy = false;
  if (res && res.status === 401) { Auth.clearSession(); toast("Your session expired. Sign in again."); route(); return; }
  if (!res || !res.ok) { const d = data && data.detail; toast(typeof d === "string" ? d : "That could not be traced. Try another mode or a clearer picture."); return; }
  const card = fileCardFromServer(f.file, data);
  fileStore[id] = { ...f, description: card.description, importId: card.importId || null, name: card.name };
  msg.fileCard = card; c.updatedAt = Date.now();
  renderThread(); scrollEnd(false);
}
function fileCardHtml(m) {
  const k = m.fileCard;
  if (k.error) return `<div class="filecard"><div class="fc-head"><b>${esc(k.name)}</b></div><div class="fc-warn">${esc(k.error)}</div></div>`;
  let h = `<div class="filecard"><div class="fc-head"><b>${esc(k.name)}</b><span class="fc-kind">${esc(String(k.kind).toUpperCase())}</span></div><div class="fc-sub">${esc(k.size)}${k.local ? " · opened in your browser, not uploaded" : ""}</div>`;
  if (k.summary) h += `<div>${esc(k.summary)}</div>`;
  if (k.previewSvg) h += `<img class="fc-trace" alt="The outline traced from your picture" src="data:image/svg+xml;charset=utf-8,${encodeURIComponent(k.previewSvg)}">`;
  if (k.rows.length) h += "<dl>" + k.rows.map(([a, b]) => `<dt>${esc(a)}</dt><dd>${esc(b)}</dd>`).join("") + "</dl>";
  if (k.dims.length) h += '<div class="fc-h">Dimensions read from the file</div><ul>' + k.dims.map((d) => `<li>${esc(d.label)}: ${d.value_mm == null ? "not readable" : esc(num2(d.value_mm)) + " mm"}${d.raw ? ` <span class="fc-sub">(${esc(d.raw)})</span>` : ""}<span class="conf ${esc(d.confidence)}">${esc(d.confidence)}</span></li>`).join("") + "</ul>";
  if (k.features.length) h += '<div class="fc-h">Features</div><ul>' + k.features.map((f) => `<li>${esc(f)}</li>`).join("") + "</ul>";
  if (k.missing.length) h += '<div class="fc-h">Not shown in the file</div><ul>' + k.missing.map((f) => `<li>${esc(f)}</li>`).join("") + "</ul>";
  if (k.numbers && k.numbers.length) h += `<div class="fc-h">Numbers with units found in the text</div><div class="fc-sub">${k.numbers.map(esc).join(", ")}</div>`;
  if (k.text) h += `<details><summary>Text found in the PDF</summary><pre>${esc(k.text)}</pre></details>`;
  (k.notes || []).concat(k.warnings || []).forEach((w) => { h += `<div class="fc-warn">${esc(w)}</div>`; });
  if (k.description) h += `<div class="fc-desc">${esc(k.description)}</div>`;
  if (k.trace || k.kindRaw === "pdf") h += traceControlsHtml(m, k);
  h += '<div class="fc-actions">';
  if (k.description) h += `<button class="btn btn-primary btn-sm" data-fuse="${m.id}">Use as my description</button>`;
  if (k.importId) h += `<button class="btn btn-primary btn-sm" data-fedit="${m.id}">Edit as a part</button>`;
  if (k.mesh) h += `<button class="btn btn-ghost btn-sm" data-fview="${m.id}">View in 3D</button>`;
  h += "</div>";
  if (k.description) h += '<div class="fc-sub" style="margin-top:8px">Check every number against your file, edit the text, then send it to build.</div>';
  return h + "</div>";
}
async function attachFile(file) {
  if (!file) return;
  if (DEMO) { toast("Sign in to attach files."); return; }
  if (S.busy) { toast("Wait for the current message to finish."); return; }
  const ext = extOf(file.name);
  let c = chat(); if (!c) { c = newChat(); S.activeId = c.id; }
  const push = (m) => { c.messages.push({ id: uid(), ...m }); c.updatedAt = Date.now(); };
  const bad = (msg) => { push({ role: "assistant", text: "", fileCard: { name: file.name, kind: ext || "file", size: fmtBytes(file.size), error: msg } }); renderThread(); scrollEnd(true); };
  push({ role: "user", text: `Attached ${file.name} (${fmtBytes(file.size)})` });
  if (c.title === "New design") c.title = "File: " + file.name.slice(0, 36);
  renderThread(); renderSide(); $("chatTitle").textContent = c.title; scrollEnd(false);
  if (file.size > MAX_UPLOAD_MB * 1048576) return bad(`That file is over ${MAX_UPLOAD_MB} MB.`);
  if (!file.size) return bad("The file is empty.");
  S.busy = true; showWorking();
  try {
    if (MESH_EXT.has(ext)) {
      const { obj, buf } = await meshObject(file);
      const id = uid(); fileStore[id] = { buffer: buf };
      c.messages.push({ id, role: "assistant", text: "", fileCard: { name: file.name, kind: ext, size: fmtBytes(file.size), rows: [], dims: [], features: [], missing: [], notes: [], warnings: ["Mesh files show shape only. To build a part from it, describe it in the chat."], description: "", local: true, mesh: ext === "stl" } });
      hideWorking(); S.busy = false; renderThread(); scrollEnd(true);
      showInViewer(obj, file.name, extOf(file.name) === "stl" ? "z" : "y");
      return;
    }
    if (!SERVER_EXT.has(ext)) { hideWorking(); S.busy = false; return bad("This file type is not supported. Use STEP, IGES, BREP, DXF, SVG, KiCad (.kicad_pcb), Gerber (a .zip or single layer), PDF, PNG, JPG, WEBP, STL, OBJ, GLB or 3MF."); }
    const fd = new FormData(); fd.append("file", file, file.name);
    let res;
    try { res = await fetch(`${BASE}/files/analyze`, { method: "POST", headers: Auth.authHeader(), body: fd }); }
    catch (e) { hideWorking(); S.busy = false; return bad("I could not reach the server. Check your connection and try again."); }
    if (res.status === 401) { hideWorking(); S.busy = false; Auth.clearSession(); toast("Your session expired. Sign in again."); route(); return; }
    let data = null; try { data = await res.json(); } catch (e) { /* empty */ }
    hideWorking(); S.busy = false;
    if (!res.ok) {
      const d = data && data.detail;
      return bad(res.status === 429 ? (typeof d === "string" ? d : "Too many files. Try again later.") : typeof d === "string" ? d : "That file could not be read.");
    }
    const id = uid(); const card = fileCardFromServer(file, data);
    fileStore[id] = { description: card.description, buffer: data.stl_base64 ? b64ToBuf(data.stl_base64) : null, importId: card.importId || null, name: card.name,
                      file: (card.trace || card.kindRaw === "pdf") ? file : null };   // kept in this tab only, so a picture can be traced again at a real size
    c.messages.push({ id, role: "assistant", text: "", fileCard: card });
    /* Never build straight from a file: say what it is, ask for sizes, ask what to do. */
    c.messages.push({ id: uid(), role: "assistant", text: describeFileReply(card, card.name || file.name), choices: [{ question: "What should I do with it?", options: ["Build a 3D part from it", "Trace it as a flat outline", "Just describe it"],
      say: ["Build a 3D part from this file. Use the sizes you read, and ask me about any that are missing before you build.", "Trace the outline of this file as a flat shape. Ask me for the real size first.", "Describe what you see in this file in more detail. Do not build anything."] }] });
    c.updatedAt = Date.now();
    renderThread(); scrollEnd(true);
    if (fileStore[id].buffer) showInViewer(stlObject(fileStore[id].buffer), card.name);
  } catch (e) {
    hideWorking(); S.busy = false; bad("I could not open that file. It may be damaged or in a variant I cannot read.");
  }
  syncSend();
}
$("attach").addEventListener("click", () => $("fileInput").click());
$("fileInput").addEventListener("change", (e) => { const f = e.target.files && e.target.files[0]; e.target.value = ""; attachFile(f); });
["dragenter", "dragover"].forEach((ev) => $("composer").addEventListener(ev, (e) => { if (e.dataTransfer && [...e.dataTransfer.types].includes("Files")) { e.preventDefault(); $("composer").classList.add("drag"); } }));
["dragleave", "drop"].forEach((ev) => $("composer").addEventListener(ev, () => $("composer").classList.remove("drag")));
$("composer").addEventListener("drop", (e) => { const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]; if (f) { e.preventDefault(); attachFile(f); } });
try {   // a prompt sent from the landing page preview
  const pre = sessionStorage.getItem("nito_prefill");
  if (pre) { $("input").value = pre; sessionStorage.removeItem("nito_prefill"); $("input").dispatchEvent(new Event("input")); }
} catch (e) { /* storage blocked */ }
/* A file attached on the landing page arrives through IndexedDB ("nito_handoff"). Picked up once, then removed. */
async function consumeHandoff() {
  try { const n = sessionStorage.getItem("nito_prefill_note"); if (n) { sessionStorage.removeItem("nito_prefill_note"); toast(n); } } catch (e) { /* storage blocked */ }
  try {
    const db = await new Promise((res, rej) => { const r = indexedDB.open("nito_handoff", 1); r.onupgradeneeded = () => r.result.createObjectStore("files"); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
    const rec = await new Promise((res, rej) => { const q = db.transaction("files", "readonly").objectStore("files").get("attachment"); q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error); });
    await new Promise((res) => { const tx = db.transaction("files", "readwrite"); tx.objectStore("files").delete("attachment"); tx.oncomplete = tx.onerror = tx.onabort = () => res(); });
    db.close();
    if (rec && rec.blob && Date.now() - rec.t < 30 * 60 * 1000) await attachFile(new File([rec.blob], rec.name, { type: rec.type }));
  } catch (e) { /* no hand-off file */ }
}
$("input").addEventListener("paste", (e) => { const f = [...((e.clipboardData && e.clipboardData.files) || [])][0]; if (f) { e.preventDefault(); attachFile(f); } });
$("threadInner").addEventListener("click", (e) => {
  const rt = e.target.closest("[data-fretrace]");
  if (rt) { const form = rt.closest("[data-ftform]"); if (form) retraceFile(rt.dataset.fretrace, form); return; }
  const ed = e.target.closest("[data-fedit]");
  if (ed) { const f = fileStore[ed.dataset.fedit]; if (f && f.importId) send("Edit " + (f.name || "this file") + " as a part", null, f.importId); return; }
  const use = e.target.closest("[data-fuse]");
  if (use) { const f = fileStore[use.dataset.fuse]; if (f && f.description) { $("input").value = f.description; autosize(); syncSend(); $("input").focus(); toast("Edit the description if needed, then send it."); } return; }
  const view = e.target.closest("[data-fview]");
  if (view) { const f = fileStore[view.dataset.fview]; if (f && f.buffer) showInViewer(stlObject(f.buffer), "File preview"); }
});

/* ============================================================ credits */
/* The header chip shows how much of the AI allowance is used, as a percent. It never shows a credit count.
   Anything that spends or checks (setBalance) just re-reads the meter. */
function setBalance(b) { S.balance = b; refreshBalance(); }
/* The note beside the picker: how many are left today if that is running low, otherwise the credits available. */
function updateAiNote() {
  const cur = S.ai && (S.ai.tiers.find((x) => x.models.some((m) => m.id === S.model)) || S.ai.tiers[0]);
  const low = cur && tierMeta(cur) && tierUsable(cur) ? `Only ${tierMeta(cur)}` : "";
  const c = S.meter && S.meter.credits != null ? Number(S.meter.credits) : null;
  $("aiNote").textContent = low || (c != null ? `${c.toLocaleString()} credits` : "");
}
function renderMeter() {
  const m = S.meter, chip = $("creditChip"), pct = m && m.used_pct != null ? m.used_pct : null;
  updateAiNote();
  if (m && m.credits != null) chip.title = `${Number(m.credits).toLocaleString()} credits available`;
  $("creditNum").textContent = pct == null ? "AI" : pct + "%";
  chip.classList.toggle("low", pct != null && pct >= 90);
  chip.setAttribute("aria-label", pct == null ? "AI usage" : "AI usage " + pct + " percent used");
}
async function refreshBalance() { S.meter = await Backend.meter(); renderMeter(); }
/* ============================================================ templates */
const DEMO_TEMPLATES = { categories: [{ id: "standard_parts", label: "Standard parts" }, { id: "assemblies", label: "Assemblies" }],
  templates: [{ id: "bearing-608", title: "608 ball bearing", category: "standard_parts", category_label: "Standard parts", summary: "8 mm bore, 22 mm outside, 7 mm wide.", tags: ["Standard size"], hint: "Try: make the bore 10 mm", part_type: "bearing", parts: 1 },
    { id: "asm-gear-shaft", title: "Gear on a shaft", category: "assemblies", category_label: "Assemblies", summary: "A 20 tooth gear fitted on an 8 mm shaft.", tags: ["2 parts"], hint: "Try: use 30 teeth", part_type: "assembly", parts: 2 }] };
async function openTemplates() {
  const data = await Backend.templates();
  if (!data) { toast("I could not load the templates. Try again."); return; }
  const m = document.createElement("div"); m.className = "modal"; m.id = "tplModal";
  let cat = "all", q = "";
  const draw = () => {
    const cards = data.templates.filter((t) => (cat === "all" || t.category === cat) && (!q || (t.title + " " + t.summary + " " + t.tags.join(" ")).toLowerCase().includes(q)));
    m.querySelector(".tpl-grid").innerHTML = cards.length ? cards.map((t) =>
      `<div class="tpl"><b>${esc(t.title)}</b><span class="muted">${esc(t.summary)}</span><div class="followups">` +
      `<span class="tag">${esc(t.category_label)}</span>${t.tags.map((g) => `<span class="tag">${esc(g)}</span>`).join("")}</div>` +
      `<button class="btn btn-primary btn-sm" data-tpl="${esc(t.id)}" data-title="${esc(t.title)}">Use template</button></div>`).join("") : "<p class=\"muted\">No templates match.</p>";
    m.querySelectorAll("[data-cat]").forEach((b) => b.classList.toggle("on", b.dataset.cat === cat));
  };
  m.innerHTML = `<div class="modal-card tpl-card"><h3>Templates</h3><p>Start from a known part, then change it by chat. A template is a free preview built by the engine.</p>` +
    `<input type="search" id="tplSearch" placeholder="Search, for example bracket" aria-label="Search templates"><div class="followups"><button class="chip" data-cat="all">All</button>` +
    data.categories.map((c) => `<button class="chip" data-cat="${esc(c.id)}">${esc(c.label)}</button>`).join("") + `</div><div class="tpl-grid"></div>` +
    `<div class="modal-foot"><button class="btn btn-ghost btn-sm" data-close>Close</button></div></div>`;
  document.body.appendChild(m); draw();
  m.addEventListener("input", (e) => { if (e.target.id === "tplSearch") { q = e.target.value.trim().toLowerCase(); draw(); } });
  m.addEventListener("click", async (e) => {
    if (e.target === m || e.target.closest("[data-close]")) { m.remove(); return; }
    const c = e.target.closest("[data-cat]"); if (c) { cat = c.dataset.cat; draw(); return; }
    const t = e.target.closest("[data-tpl]"); if (t) { m.remove(); await send("Start from the template: " + t.dataset.title, t.dataset.tpl); }
  });
}

// AI usage is bought through a plan now, so the usage chip and "out of allowance" prompts go to the plans page.
function openCredits() { window.location.href = "pricing.html"; }

/* ============================================================ assembly view */
const ASM_STARTER = { name: "wheel_corner_module", root: "subframe",
  parts: [{ id: "subframe", part_type: "subframe", parameters: {} }, { id: "arm", part_type: "control_arm", parameters: {} }, { id: "ball_joint", part_type: "ball_joint", parameters: {} },
    { id: "knuckle", part_type: "steering_knuckle", parameters: {} }, { id: "hub", part_type: "wheel_hub", parameters: {} }, { id: "rotor", part_type: "brake_rotor", parameters: {} }],
  mates: [{ a: "subframe.left_pivot_front", b: "arm.pivot_front" }, { a: "subframe.left_pivot_rear", b: "arm.pivot_rear" }, { a: "arm.ball_joint_socket", b: "ball_joint.housing" },
    { a: "ball_joint.stud", b: "knuckle.ball_joint_seat" }, { a: "knuckle.bearing_bore", b: "hub.bearing_journal" }, { a: "hub.rotor_face", b: "rotor.hub_face" },
    { a: "hub.rotor_pilot", b: "rotor.hub_bore" }, { a: "hub.stud_pattern", b: "rotor.bolt_pattern" }] };
let asmLoaded = false;
function asmErr(m) { return `<div class="asm-err">${esc(m)}</div>`; }
function asmTab(name) {
  document.querySelectorAll(".asm-tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.asm === name)));
  document.querySelectorAll(".asm-panel").forEach((p) => p.classList.toggle("on", p.id === "asm-" + name));
}
async function openAsm(tab) {
  closeSide(); $("asmView").hidden = false; asmTab(tab || "start");
  if (!$("asmSpec").value) $("asmSpec").value = JSON.stringify(ASM_STARTER, null, 2);
  if (asmLoaded) return; asmLoaded = true;
  const data = await Backend.templates();
  const list = data ? data.templates.filter((t) => t.category === "assemblies") : [];
  $("asmTpls").innerHTML = list.length ? list.map((t) => `<div class="tpl"><b>${esc(t.title)}</b><span class="muted">${esc(t.summary)}</span><div class="followups">${t.tags.map((g) => `<span class="tag">${esc(g)}</span>`).join("")}</div><button class="btn btn-primary btn-sm" data-asm-tpl="${esc(t.id)}" data-title="${esc(t.title)}">Use assembly</button></div>`).join("") : `<p class="muted">${data ? "No ready assemblies yet." : "I could not load the assemblies. Close this and try again."}</p>`;
  if (!data) asmLoaded = false;
  const cat = await api("GET", "/api/assembly/catalog");
  if (!cat.ok) { $("asmCat").innerHTML = asmErr(cat.detail || "Could not load the catalog."); return; }
  const c = cat.data, named = c.named_assemblies || {}, ifs = c.interfaces || {};
  const rows = Array.isArray(ifs) ? ifs : Object.keys(ifs).map((k) => ({ part_type: k, interfaces: ifs[k] }));
  $("asmCat").innerHTML = `<div class="asm-card"><h4>Named assemblies</h4>${Object.keys(named).map((k) => `<p><b>${esc(k.replace(/_/g, " "))}</b><br>Try saying: <code>${esc(named[k][0])}</code></p>`).join("") || "None yet."}</div>` +
    `<div class="asm-card"><h4>Parts you can mate</h4><div class="sc"><table><tr><th>Part</th><th>Interfaces</th></tr>${rows.map((r) => { let l = r.interfaces || r.names || []; l = Array.isArray(l) ? l.map((i) => typeof i === "string" ? i : i.name + (i.kind ? ` (${i.kind})` : "")) : Object.keys(l); return `<tr><td>${esc(r.part_type || r.name || "")}</td><td>${esc(l.join(", "))}</td></tr>`; }).join("")}</table></div></div>` +
    `<div class="asm-card"><h4>What can mate with what</h4>${(c.mating_rules || []).map((p) => `<span class="asm-pill">${esc(p[0])} ↔ ${esc(p[1])}</span> `).join("") || "Nothing listed."}</div>`;
}
function asmSpec() { try { return { spec: JSON.parse($("asmSpec").value) }; } catch (e) { return { error: "The spec is not valid JSON: " + e.message }; } }
async function asmCheck() {
  const r = asmSpec(), out = $("asmOut"); if (r.error) { out.innerHTML = asmErr(r.error); return; }
  const b = $("asmRun"); b.disabled = true; out.innerHTML = `<p class="asm-note">Checking...</p>`;
  const res = await api("POST", "/api/assembly/analyze", { spec: r.spec }); b.disabled = false;
  if (res.authExpired) { out.innerHTML = asmErr("Your session expired. Sign in again."); return; }
  if (!res.ok) { out.innerHTML = asmErr(res.detail); return; }
  const a = res.data, f = a.findings || [], errs = f.filter((x) => x.severity === "error").length;
  const pos = (p) => p ? (p.position || p.translation || []).map((v) => Number(v).toFixed(1)).join(", ") : "not placed";
  out.innerHTML = `<div class="asm-card"><h4>${esc(a.name || "Assembly")} <span class="asm-pill ${a.ok ? "ok" : "error"}">${a.ok ? "Fits together" : errs + " problem" + (errs === 1 ? "" : "s")}</span></h4><p class="asm-note">Build order: ${esc((a.build_order || []).join(" → "))}</p></div>` +
    `<div class="asm-card"><h4>Findings</h4>${f.length ? `<div class="sc"><table><tr><th>Level</th><th>What</th><th>Where</th></tr>${f.map((x) => `<tr><td><span class="asm-pill ${esc(x.severity)}">${esc(x.severity)}</span></td><td>${esc(x.message)}</td><td>${esc([x.a, x.b].filter(Boolean).join(" ↔ "))}</td></tr>`).join("")}</table></div>` : `<span class="asm-pill ok">No findings</span>`}</div>` +
    `<div class="asm-card"><h4>Parts</h4><div class="sc"><table><tr><th>Part</th><th>Type</th><th>Position (mm)</th><th>Placed by</th></tr>${(a.parts || []).map((p) => `<tr><td>${esc(p.id)}</td><td>${esc(p.part_type)}</td><td>${esc(pos(p.placement))}</td><td>${esc(p.placed_by || "")}</td></tr>`).join("")}</table></div></div>`;
}
async function asmImpact() {
  const r = asmSpec(), out = $("asmOutWhat"); if (r.error) { out.innerHTML = asmErr(r.error); return; }
  let chg; try { chg = JSON.parse($("asmChg").value || "{}"); } catch (e) { out.innerHTML = asmErr("The changes are not valid JSON."); return; }
  const b = $("asmWhat"); b.disabled = true; out.innerHTML = `<p class="asm-note">Working it out...</p>`;
  const res = await api("POST", "/api/assembly/impact", { spec: r.spec, part_id: $("asmPart").value.trim(), changes: chg }); b.disabled = false;
  if (!res.ok) { out.innerHTML = asmErr(res.authExpired ? "Your session expired. Sign in again." : res.detail); return; }
  out.innerHTML = `<div class="asm-card"><h4>Impact</h4><pre class="sc" style="white-space:pre-wrap;margin:0;font-size:.78rem">${esc(JSON.stringify(res.data, null, 2))}</pre></div>`;
}
const TOOLS = { aerospace: ["Aerospace", "aerospace.html"], civil: ["Civil tools", "civil.html"], analysis: ["Stress analysis", "analysis.html"], automation: ["Automation", "automation.html"], learn: ["Learn", "learn.html"], import: ["Import and edit", "import.html"], refine: ["Prompt refine", "refine.html"] };
function openTool(k) {
  const t = TOOLS[k]; if (!t) return;
  closeSide(); $("asmView").hidden = true; $("toolTitle").textContent = t[0];
  $("toolFrame").src = t[1] + "?embed=1"; $("toolView").hidden = false;
}
function closeTool() { $("toolView").hidden = true; $("toolFrame").removeAttribute("src"); }
document.querySelectorAll("[data-tool]").forEach((b) => b.addEventListener("click", () => openTool(b.dataset.tool)));
$("toolClose").addEventListener("click", closeTool);
$("asmChip").addEventListener("click", () => { closeTool(); openAsm("start"); });
$("openAsm").addEventListener("click", () => { closeTool(); openAsm("start"); });
$("asmClose").addEventListener("click", () => { $("asmView").hidden = true; });
$("asmRun").addEventListener("click", asmCheck);
$("asmWhat").addEventListener("click", asmImpact);
$("asmReset").addEventListener("click", () => { $("asmSpec").value = JSON.stringify(ASM_STARTER, null, 2); });
document.querySelector(".asm-tabs").addEventListener("click", (e) => { const b = e.target.closest("[data-asm]"); if (b) asmTab(b.dataset.asm); });
function planVehicle(text) { const t = (text || "").trim(); if (!t) return; $("asmView").hidden = true; return send(t); }
$("asmVehicle").addEventListener("click", (e) => { const b = e.target.closest("[data-veh]"); if (b) planVehicle(b.dataset.veh); });
$("asmVehGo").addEventListener("click", () => { const t = $("asmVehText").value.trim(); if (t) { $("asmVehText").value = ""; planVehicle("Vehicle: " + t); } });
$("asmTpls").addEventListener("click", async (e) => { const b = e.target.closest("[data-asm-tpl]"); if (!b) return; $("asmView").hidden = true; await send("Start from the template: " + b.dataset.title, b.dataset.asmTpl); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { if (!$("toolView").hidden) closeTool(); else if (!$("asmView").hidden) $("asmView").hidden = true; } });

/* ============================================================ composer */
function autosize() { const t = $("input"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 180) + "px"; }
$("input").addEventListener("input", () => { autosize(); syncSend(); });
$("input").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !IS_TOUCH) { e.preventDefault(); send($("input").value); } });
$("send").addEventListener("click", () => { if (!$("input").value.trim()) { $("input").focus(); return; } send($("input").value); });

/* ============================================================ events */
function openSide() { $("side").classList.add("open"); $("scrim").classList.add("on"); }
function closeSide() { $("side").classList.remove("open"); if (!$("app").classList.contains("canvas-open") || innerWidth > 1180) $("scrim").classList.remove("on"); }
$("menuBtn").addEventListener("click", openSide);
$("sideClose").addEventListener("click", closeSide);
$("scrim").addEventListener("click", () => { closeSide(); if (innerWidth <= 1180) closeCanvas(); $("scrim").classList.remove("on"); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeSide(); if (innerWidth <= 1180) closeCanvas(); } });
$("cvClose").addEventListener("click", closeCanvas);
$("canvasBtn").addEventListener("click", () => { const c = chat(), p = c && lastPart(c); if (p) openCanvas(S.activePartId || p.id); else toast("Build a part first."); });
$("creditChip").addEventListener("click", openCredits);
$("newChat").addEventListener("click", () => { S.activeId = null; S.activePartId = null; closeCanvas(); closeSide(); renderAll(); $("input").focus(); });
$("chatSearch").addEventListener("input", renderSide);
$("modeSwitch").addEventListener("click", (e) => { const b = e.target.closest("[data-mode]"); if (b) setMode(b.dataset.mode); });
$("panel").addEventListener("click", (e) => {
  const say = e.target.closest("[data-guided-say]"); if (say) { send(say.dataset.guidedSay); return; }
  const ver = e.target.closest("[data-pro-version]"); if (ver) { openCanvas(ver.dataset.proVersion, "specs"); return; }
  const tab = e.target.closest("[data-pro-tab]"); if (tab) { S.tab = tab.dataset.proTab; renderCanvas(); }
});
$("threadInner").addEventListener("click", homeClick);
$("threadInner").addEventListener("keydown", (e) => { if (e.target.id === "homeInput" && e.key === "Enter" && !e.shiftKey && !IS_TOUCH) { e.preventDefault(); homeSend(); } });
$("signOut").addEventListener("click", async () => { await Auth.signOut(); if (DEMO) location.href = "studio.html"; else route(); });
$("tReset").addEventListener("click", viewerReset);
$("tWire").addEventListener("click", (e) => { V.wire = !V.wire; e.currentTarget.setAttribute("aria-pressed", V.wire); applyWire(); });
$("tOrtho").addEventListener("click", (e) => { const on = V.camera !== V.ortho; setOrtho(on); e.currentTarget.setAttribute("aria-pressed", String(on)); });
$("tSection").addEventListener("click", (e) => {
  if (!V.mesh) return; SEC.on = !SEC.on; e.currentTarget.setAttribute("aria-pressed", String(SEC.on)); applySection(); sheetSync();
});
$("tParts").addEventListener("click", () => { if (AP.open) apClose(); else apOpen(); });
$("apClose").addEventListener("click", apClose);
$("apShowAll").addEventListener("click", () => apDispatch({ type: "showAll" }));
$("apGhost").addEventListener("click", () => apDispatch({ type: "ghost", on: !AP.state.ghost }));
$("apList").addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-ap]"), row = ev.target.closest(".ap-row"); if (!b || !row) return;
  const name = row.dataset.name;
  if (b.dataset.ap === "eye") apDispatch({ type: "toggle", name });
  else if (b.dataset.ap === "pick") apDispatch({ type: "select", name });
  else if (b.dataset.ap === "branch") apDispatch({ type: "branch", names: Panel.branchOf(AP.rows, name) });
});
$("apDetail").addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-ap]"), sel = AP.state.selected; if (!b || !sel) return;
  if (b.dataset.ap === "isolate") apDispatch({ type: "isolate", name: sel });
  else if (b.dataset.ap === "clear") apDispatch({ type: "select", name: sel });
});
$("tExplode").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  if (!V.mesh || btn.disabled) return;
  if (!V.exp) {
    btn.disabled = true;
    let real = null;
    try { viewerStatus("Pulling the parts apart", true); real = await explodeSetupReal(); } catch (_) { real = null; }
    viewerStatus(""); btn.disabled = false;
    if (!V.mesh) return;
    if (!real && !explodeSetup()) { toast("This part is one solid, so there is nothing to pull apart."); return; }
    V.exp = true; explodeApply($("expT").value / 100);
    const w = V.islands && V.islands.warnings && V.islands.warnings[0]; if (w) toast(w);
  } else { V.exp = false; explodeApply(0); }
  btn.setAttribute("aria-pressed", String(V.exp)); sheetSync();
});
document.querySelectorAll("#cvSheet [data-axis]").forEach((b) => b.addEventListener("click", () => {
  SEC.axis = b.dataset.axis; document.querySelectorAll("#cvSheet [data-axis]").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); applySection();
}));
$("secT").addEventListener("input", (e) => { SEC.t = e.target.value / 100; applySection(); });
$("secFlip").addEventListener("click", () => { SEC.flip = !SEC.flip; applySection(); });
$("expT").addEventListener("input", (e) => { if (V.exp) explodeApply(e.target.value / 100); });
function stepVersion(d) { const sel = $("cvVersion"), i = sel.selectedIndex + d; if (i < 0 || i >= sel.options.length) return; sel.selectedIndex = i; sel.dispatchEvent(new Event("change")); }
$("cvPrev").addEventListener("click", () => stepVersion(-1)); $("cvNext").addEventListener("click", () => stepVersion(1));
$("tGrid").addEventListener("click", (e) => { V.grid = !V.grid; e.currentTarget.setAttribute("aria-pressed", V.grid); if (V.gridObj) V.gridObj.visible = V.grid; });
$("tUp").addEventListener("click", () => toggleUp(true));
relabelSection(); $("tUp").textContent = upLabel(); $("tUp").title = `Up axis: ${upLabel()}. Click to switch.`;
$("tAxes").addEventListener("click", (e) => { V.axesOn = !V.axesOn; e.currentTarget.setAttribute("aria-pressed", String(V.axesOn)); if (V.axesObj) V.axesObj.visible = V.axesOn; });

/* ---- symbol row under the prompt box: insert Greek letters and engineering signs at the cursor ---- */
const SYMBOLS = [["α", "alpha"], ["β", "beta"], ["γ", "gamma"], ["δ", "delta"], ["θ", "theta"], ["φ", "phi"], ["ω", "omega"], ["π", "pi"],
  ["µ", "micro"], ["Ω", "ohm"], ["Δ", "delta, change"], ["Ø", "diameter"], ["°", "degrees"], ["±", "plus or minus"], ["×", "times"]];
$("symRow").innerHTML = SYMBOLS.map(([ch, name]) => `<button type="button" data-sym="${ch}" aria-label="${name}" title="${name}">${ch}</button>`).join("");
$("symBtn").addEventListener("click", (e) => {
  const row = $("symRow"); row.hidden = !row.hidden; e.currentTarget.setAttribute("aria-expanded", String(!row.hidden));
});
$("symRow").addEventListener("mousedown", (e) => { if (e.target.closest("[data-sym]")) e.preventDefault(); });   // keep the cursor in the box
$("symRow").addEventListener("click", (e) => {
  const b = e.target.closest("[data-sym]"); if (!b) return;
  const t = $("input"), a = t.selectionStart ?? t.value.length, z = t.selectionEnd ?? a;
  t.setRangeText(b.dataset.sym, a, z, "end"); t.focus(); t.dispatchEvent(new Event("input", { bubbles: true }));
});
$("cvVersion").addEventListener("change", (e) => { S.activePartId = e.target.value; renderCanvas(); viewerShow(partOf(chat(), S.activePartId)); });
document.querySelector(".tabs").addEventListener("click", (e) => { const t = e.target.closest(".tab"); if (!t) return; S.tab = t.dataset.tab; renderCanvas(); });

$("chatList").addEventListener("click", async (e) => {
  const del = e.target.closest("[data-del]");
  if (del) {
    if (!confirm("Delete this design chat?")) return;
    const id = del.dataset.del, c = S.chats.find((x) => x.id === id);
    if (c && c.remote) { const r = await api("DELETE", `/chats/${id}`); if (!r.ok && !r.authExpired) { toast(r.detail || "Could not delete that chat."); return; } }
    S.chats = S.chats.filter((x) => x.id !== id);
    if (S.activeId === id) { S.activeId = null; S.activePartId = null; closeCanvas(); }
    save(); renderAll(); return;
  }
  const open = e.target.closest("[data-open]");
  if (open) {
    const c = S.chats.find((x) => x.id === open.dataset.open); if (!c) return;
    closeSide(); closeCanvas();
    if (!c.loaded) { S.activeId = c.id; $("threadInner").innerHTML = '<div class="chat-empty">Opening chat...</div>'; if (!(await loadChat(c))) { S.activeId = null; renderAll(); route(); return; } }
    S.activeId = c.id; const p = lastPart(c); S.activePartId = p ? p.id : null;
    renderAll(); scrollEnd(false);
  }
});
$("threadInner").addEventListener("input", (e) => {
  const t = e.target.closest("[data-card-note]"); if (!t) return;
  const m = cardMsg(t); if (m) m.cardNote = t.value;
});
$("threadInner").addEventListener("click", async (e) => {
  const cc = e.target.closest("[data-card-chip]"); if (cc) { cardToggle(cc); return; }
  const cs = e.target.closest("[data-card-skip]"); if (cs) { send("just build it"); return; }
  const cg = e.target.closest("[data-card-go]"); if (cg) { send(cardAnswer(cg)); return; }
  const say = e.target.closest("[data-say]"); if (say) { send(say.dataset.say); return; }
  const ec = e.target.closest("[data-edit-param]"); if (ec) { editChip(ec); return; }
  const rt = e.target.closest("[data-retry]");
  if (rt) {
    const c = chat(), i = c ? c.messages.findIndex((m) => m.id === rt.dataset.retry) : -1;
    if (i > 0 && !S.busy) { const t = c.messages[i].retry; c.messages.splice(i - 1, 2); renderThread(); send(t); }
    return;
  }
  const buy = e.target.closest("[data-buy]"); if (buy) { openCredits(); return; }
  const gen = e.target.closest("[data-generate]"); if (gen) { await generateFiles(gen, gen.dataset.generate); return; }
  const ex = e.target.closest("[data-export]");
  if (ex) { S.activePartId = ex.dataset.export; openCanvas(ex.dataset.export, "files"); return; }
  const pt = e.target.closest("[data-part]"); if (pt) openCanvas(pt.dataset.part, pt.dataset.tab || "specs");
});
$("panel").addEventListener("click", async (e) => {
  const c = chat(), part = c && partOf(c, S.activePartId); if (!part) return;
  const cgd = e.target.closest("[data-cg-dl]"); if (cgd) { await codegenDownload(cgd, part, cgd.dataset.cgDl); return; }
  const gen = e.target.closest("[data-generate]"); if (gen) { await generateFiles(gen, part.id); return; }
  const proc = e.target.closest("[data-proc]"); if (proc) { S.checkProc = proc.dataset.proc; renderCanvas(); return; }
  const chk = e.target.closest("[data-check]"); if (chk) { await runCheck(chk, part, chk.dataset.check); return; }
  if (e.target.closest("[data-bom-csv]")) {
    const csv = part.facts && part.facts.assembly && part.facts.assembly.bom_csv;
    if (csv) await blobDownload(new Blob([csv], { type: "text/csv" }), "parts_list.csv");
    return;
  }
  if (e.target.closest("[data-req-add]")) {
    const input = $("reqInput"), text = input ? input.value.trim() : "";
    if (text) await changeRequirements(c, () => api("POST", `/chats/${c.id}/requirements`, { text }));
    return;
  }
  const rm = e.target.closest("[data-req-remove]");
  if (rm) { await changeRequirements(c, () => api("DELETE", `/chats/${c.id}/requirements/${rm.dataset.reqRemove}`)); return; }
  const fill = e.target.closest("[data-fill]");
  if (fill) { const i = $("input"); i.value = fill.dataset.fill; i.focus(); i.setSelectionRange(i.value.length, i.value.length); return; }
  const vx = e.target.closest("[data-veh-exploded]");
  if (vx) { vx.disabled = true; try { await openExploded(part); } finally { vx.disabled = false; } return; }
  const vp = e.target.closest("[data-veh-package]");
  if (vp) {
    vp.disabled = true; const t = vp.textContent; vp.textContent = "Building";
    try { await downloadVehiclePackage(part); } catch (err) { toast(err.message || "Download failed."); }
    vp.disabled = false; vp.textContent = t; return;
  }
  const dl = e.target.closest("[data-dl]");
  if (dl) {
    dl.disabled = true; const t = dl.textContent; dl.textContent = "Building";
    try { await Backend.exportFile(part, dl.dataset.dl); } catch (err) { toast(err.message || "Download failed."); }
    dl.disabled = false; dl.textContent = t; return;
  }});


/* ============================================================ gate + routing */
function showGate(show) { $("gate").hidden = !show; $("app").hidden = show; }
Auth.onError = (e) => { $("gateErr").textContent = (e && e.message) || "Sign-in failed."; };

function renderAll() {
  const c = chat();
  $("chatTitle").textContent = c ? c.title : "New design";
  renderModeSwitch(); renderSide(); renderThread(); renderCanvas();
}
function fillAccount() {
  const s = Auth.getSession(), name = DEMO ? "Demo account" : Auth.displayName(s);
  $("acctName").textContent = name; $("avatar").textContent = (name.replace(/^0x/, "")[0] || "N");
  $("acctSub").textContent = DEMO ? "Sample data" : (s && s.email ? "Google" : "Signed in");
}
/* ============================================================ AI picker */
const DEMO_AI = { plan: "pro", default: "basic:deepseek", tiers: [
  { id: "engine", label: "Engine", messages_per_day: null, messages_left: null, models: [{ id: "engine:rules", label: "No AI (engine only)", class: "standard", available: true, locked: false }] },
  { id: "basic", label: "Basic", messages_per_day: null, messages_left: null, models: [{ id: "basic:deepseek", label: "DeepSeek", class: "standard", available: true, locked: false }] },
  { id: "plus", label: "Plus", messages_per_day: null, messages_left: null, models: [{ id: "plus:gpt", label: "GPT", class: "expert", available: true, locked: false }, { id: "plus:qwen", label: "Qwen", class: "standard", available: true, locked: false }] },
  { id: "advanced", label: "Advanced", messages_per_day: null, messages_left: null, models: [{ id: "advanced:claude", label: "Claude", class: "expert", available: true, locked: true, requires_plan: "max" }] }
] };
try { S.model = localStorage.getItem("nitocad_studio_model") || "basic:deepseek"; } catch (e) { S.model = "basic:deepseek"; }
/* The picker names the real model: DeepSeek, GPT and Claude. */
const TIER_NAME = { engine: "No AI", basic: "DeepSeek", plus: "GPT", advanced: "Claude" };
const tierName = (t) => TIER_NAME[t.id] || t.label;
const modelOk = (t, m) => !!m && m.available && !m.locked && (t.id !== "plus" || m.class !== "standard");
const pickModel = (t) => t.models.find((m) => modelOk(t, m));
const tierUsable = (t) => !!pickModel(t);
const planName = (p) => (p === "max" ? "Max" : "Pro");
const tierMeta = (t) => {
  if (tierUsable(t)) {
    const low = t.messages_per_day != null && t.messages_left <= Math.max(5, Math.floor(t.messages_per_day * 0.1));
    return low ? `${t.messages_left} left today` : "";
  }
  const locked = t.models.find((m) => m.available && m.locked && (t.id !== "plus" || m.class !== "standard"));
  return locked ? planName(locked.requires_plan) : "Soon";
};
async function loadAi() {
  if (DEMO) S.ai = DEMO_AI;
  else {
    if (!Auth.getSession()) return;
    const r = await api("GET", "/ai/models");
    if (!r.ok) return;
    S.ai = r.data;
  }
  const usable = S.ai.tiers.flatMap((t) => t.models.filter((m) => modelOk(t, m)).map((m) => m.id));
  if (!usable.includes(S.model)) S.model = S.ai.default;
  renderAiBar();
}
function refreshAi() { loadAi().catch(() => {}); }
function setTier(id) {
  const t = S.ai && S.ai.tiers.find((x) => x.id === id);
  if (!t || !tierUsable(t)) return;
  if (!modelOk(t, t.models.find((m) => m.id === S.model))) S.model = pickModel(t).id;
  try { localStorage.setItem("nitocad_studio_model", S.model); } catch (err) { /* private mode */ }
  renderAiBar();
}
function renderAiBar() {
  if (!S.ai) return;
  const cur = S.ai.tiers.find((x) => x.models.some((m) => m.id === S.model)) || S.ai.tiers[0];
  $("tierLabel").textContent = tierName(cur);
  $("tierMenu").innerHTML = S.ai.tiers.map((t) => {
    const ok = tierUsable(t), on = t.id === cur.id;
    const meta = tierMeta(t);
    return `<li role="option" tabindex="${ok ? 0 : -1}" data-tier="${esc(t.id)}" aria-selected="${on}" ${ok ? "" : 'aria-disabled="true"'} class="${on ? "on" : ""}${ok ? "" : " off"}"><span>${esc(tierName(t))}</span><small>${esc(meta)}</small></li>`;
  }).join("");
  updateAiNote();
  if ($("main").classList.contains("is-home")) renderThread();     // Home shows the same AI choices
}
function tierMenu(open) {
  const m = $("tierMenu"), b = $("tierBtn");
  m.hidden = !open; b.setAttribute("aria-expanded", String(open));
  if (open) { const on = m.querySelector(".on") || m.querySelector("li:not(.off)"); if (on) on.focus(); }
}
$("tierBtn").addEventListener("click", () => { if (S.ai) tierMenu($("tierMenu").hidden); else refreshAi(); });
$("tierMenu").addEventListener("click", (e) => { const li = e.target.closest("[data-tier]"); if (!li || li.classList.contains("off")) return; setTier(li.dataset.tier); tierMenu(false); $("tierBtn").focus(); });
$("tierMenu").addEventListener("keydown", (e) => {
  const items = [...$("tierMenu").querySelectorAll("li:not(.off)")], i = items.indexOf(document.activeElement);
  if (e.key === "ArrowDown") { e.preventDefault(); (items[i + 1] || items[0]).focus(); }
  else if (e.key === "ArrowUp") { e.preventDefault(); (items[i - 1] || items[items.length - 1]).focus(); }
  else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); if (document.activeElement.dataset.tier) document.activeElement.click(); }
  else if (e.key === "Escape") { tierMenu(false); $("tierBtn").focus(); }
});
document.addEventListener("click", (e) => { if (!e.target.closest("#tierPick")) tierMenu(false); });
/* Templates never depended on the model list: bind it at start so it works even if /ai/models is slow or fails. */
$("tplBtn").addEventListener("click", openTemplates);

async function loadConfig() {
  document.querySelector(".fineprint").textContent = "Previews and changes are free. Generate the full files when you are ready. Check dimensions before you manufacture.";
}
let booted = false;
function route() {
  const signed = DEMO || !!Auth.getSession();
  if (!signed) { showGate(true); booted = false; Auth.initGoogle([$("gateGoogle"), $("gateSignUp")]).then(ok => { if (ok) $("gateBonus").style.display = ""; }); return; }
  showGate(false);
  if (Auth.showWelcome) Auth.showWelcome();
  if (!booted) { booted = true; fillAccount(); refreshBalance(); loadConfig(); loadAi(); load().then(() => { if (!Auth.getSession() && !DEMO) return route(); renderAll(); consumeHandoff(); if (location.hash === "#assembly") openAsm("start"); else if (/^#tool=/.test(location.hash)) openTool(location.hash.slice(6)); else if (!IS_TOUCH) $("input").focus(); }); }
}
Auth.onChange(() => route());
route();
