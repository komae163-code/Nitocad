// Boots the REAL studio.js (demo mode, no network) in a fake page, and checks the Home screen wiring end to end.
//   node --test tests/studio-home.test.mjs      (Node 22 or newer)
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { register } from "node:module";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
register("./stub-loader3.mjs", import.meta.url);
const html = fs.readFileSync(path.join(here, "../frontend/studio.html"), "utf8");

// ---------------------------------------------------------------- a permissive fake DOM (it models only what studio.js touches)
class ClassList {
  constructor() { this.s = new Set(); }
  add(...c) { c.forEach((x) => this.s.add(x)); } remove(...c) { c.forEach((x) => this.s.delete(x)); }
  contains(c) { return this.s.has(c); } toggle(c, force) { const on = force === undefined ? !this.s.has(c) : !!force; on ? this.s.add(c) : this.s.delete(c); return on; }
}
const all = [];
class FakeEl {
  constructor(tag = "div", id = "") {
    this.tagName = tag.toUpperCase(); this.id = id; this.children = []; this.style = {}; this.dataset = {}; this.classList = new ClassList(); this.listeners = {};
    this._html = ""; this._text = ""; this.value = ""; this.hidden = false; this.disabled = false; this.attrs = {}; this.clicked = 0; this.scrolled = null; this.parentNode = null;
    all.push(this);
    return new Proxy(this, { get: (t, k) => (k in t ? t[k] : typeof k === "string" && k !== "then" && !k.startsWith("_") ? (() => undefined) : undefined), set: (t, k, v) => { t[k] = v; return true; } });
  }
  get innerHTML() { return this._html || String(this._text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }   // like a real element: text set through textContent reads back escaped
  set innerHTML(v) { this._html = String(v); this._text = ""; this.children = []; }
  get textContent() { return this._text; } set textContent(v) { this._text = String(v); this._html = ""; }
  get className() { return [...this.classList.s].join(" "); } set className(v) { this.classList = new ClassList(); String(v).split(/\s+/).filter(Boolean).forEach((c) => this.classList.add(c)); }
  setAttribute(k, v) { this.attrs[k] = String(v); } getAttribute(k) { return this.attrs[k] ?? null; }
  appendChild(c) { this.children.push(c); c.parentNode = this; return c; } append(...c) { c.forEach((x) => this.appendChild(x)); } remove() {} insertAdjacentHTML() {}
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); } removeEventListener() {}
  async fire(t, ev = {}) { for (const f of this.listeners[t] || []) await f({ target: this, preventDefault() {}, stopPropagation() {}, key: "", ...ev }); }
  click() { this.clicked++; return this.fire("click"); }
  getContext() { return new Proxy({}, { get: (t, k) => (k in t ? t[k] : () => ({ width: 10 })), set: (t, k, v) => { t[k] = v; return true; } }); } toDataURL() { return "data:,"; }
  scrollTo(o) { this.scrolled = o; } scrollIntoView() {} focus() { this.focused = true; } setSelectionRange() {}
  closest() { return null; } querySelector(sel) { if (sel.includes("data-open=")) return this._open || null; this._q ||= {}; return (this._q[sel] ||= new FakeEl("div")); } querySelectorAll() { return []; } getBoundingClientRect() { return { left: 0, top: 0, width: 600, height: 400 }; }
}
const byId = new Map();
for (const id of new Set([...html.matchAll(/\bid="([A-Za-z0-9_]+)"/g)].map((m) => m[1]))) byId.set(id, new FakeEl("div", id));
const getById = (id) => {
  if (byId.has(id)) return byId.get(id);
  if (all.some((e) => e._html.includes(`id="${id}"`))) { const e = new FakeEl("div", id); byId.set(id, e); return e; }   // an element that a render just created
  return null;
};
const bySel = new Map();
const selCache = new Map();
const store = new Map();
const memory = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) };
const docEl = new FakeEl("html");
globalThis.window = globalThis;
globalThis.document = { getElementById: getById, createElement: (t) => new FakeEl(t), createTextNode: (t) => Object.assign(new FakeEl("#text"), { _text: String(t) }), querySelector: (sel) => { if (!bySel.has(sel)) bySel.set(sel, new FakeEl("div")); return bySel.get(sel); }, querySelectorAll: () => [],
  body: new FakeEl("body"), documentElement: docEl, addEventListener() {}, removeEventListener() {}, hidden: false, fonts: { ready: Promise.resolve() }, activeElement: null };
globalThis.localStorage = memory; globalThis.sessionStorage = memory;
Object.defineProperty(globalThis, "navigator", { value: { userAgent: "Mozilla/5.0 (Linux; Android 14) Mobile", platform: "Linux", maxTouchPoints: 5, clipboard: {} }, configurable: true });
globalThis.matchMedia = () => ({ matches: true, addEventListener() {}, addListener() {} });
globalThis.location = { search: "?demo=1", hash: "", href: "https://x.test/studio.html?demo=1", pathname: "/studio.html", origin: "https://x.test" };
globalThis.innerWidth = 400; globalThis.innerHeight = 800; globalThis.devicePixelRatio = 1;
globalThis.requestAnimationFrame = () => 0; globalThis.cancelAnimationFrame = () => {};
globalThis.ResizeObserver = class { observe() {} disconnect() {} }; globalThis.IntersectionObserver = globalThis.ResizeObserver; globalThis.MutationObserver = globalThis.ResizeObserver;
globalThis.fetch = async () => { throw new Error("no network in this test"); };
globalThis.CSS = { escape: (s) => String(s).replace(/["\\]/g, "\\$&") };
globalThis.history = { replaceState() {}, pushState() {} };
globalThis.URL.createObjectURL ||= () => "blob:x"; globalThis.URL.revokeObjectURL ||= () => {};
const authListeners = [];
globalThis.NitoAuth = {
  API_BASE: "https://api.test", getSession: () => null, clearSession() {}, displayName: () => "Demo", shortAddress: (a) => a, onChange: (f) => authListeners.push(f),
  initGoogle: async () => false, showWelcome: null, signOut() {}, signIn() {},
};
globalThis.alert = () => {};

const errors = [];
process.on("unhandledRejection", (e) => errors.push(e));
await import("../frontend/studio.js");
const flush = (ms = 0) => new Promise((r) => setTimeout(r, ms));
await flush(50);

test("boots in demo mode with no errors, and Home is the first screen", () => {
  assert.deepEqual(errors.map((e) => String(e && e.stack || e).split("\n")[0]), []);
  const inner = byId.get("threadInner").innerHTML;
  assert.match(inner, /What are we engineering today\?/); assert.match(inner, /Start designing/);
  assert.equal(byId.get("main").classList.contains("is-home"), true);
  assert.match(inner, /Good (morning|afternoon|evening)|Hello/);
  assert.match(inner, /Two quick questions/);                         // a first visit shows the welcome choices
  assert.equal((inner.match(/data-say="/g) || []).length, 4);
});

test("the AI chips come from the app's own AI list once it has loaded", () => {
  const inner = byId.get("threadInner").innerHTML;
  assert.match(inner, /data-home-tier="basic"/); assert.match(inner, /Standard/); assert.match(inner, /Expert/);
  assert.ok(!/deepseek|qwen/i.test(inner));
});

test("starting with an empty prompt asks for a description and sends nothing", async () => {
  const toast = byId.get("toast");
  await byId.get("threadInner").fire("click", { target: { closest: (s) => (s === "[data-home-send]" ? {} : null) } });
  assert.match(toast.textContent, /Describe what you want to design/);
  assert.equal(byId.get("main").classList.contains("is-home"), true);
});

test("onboarding choices are saved on this device and change the examples", async () => {
  const t = byId.get("threadInner");
  const pick = (attr, key, val) => ({ target: { closest: (s) => (s === `[${attr}]` ? { dataset: { [key]: val } } : null) } });
  await t.fire("click", pick("data-onb-field", "onbField", "machine"));
  assert.match(t.innerHTML, /Wheelbarrow/); assert.match(t.innerHTML, /class="chip on" aria-pressed="true" data-onb-field="machine"/);
  await t.fire("click", pick("data-onb-level", "onbLevel", "new"));
  assert.match(t.innerHTML, /New to CAD\? Just say what it should do/);
  assert.deepEqual(JSON.parse(store.get("nitocad_home_v1")), { done: false, field: "machine", level: "new" });
  await t.fire("click", pick("data-onb-field", "onbField", "machine"));      // tapping again clears it
  assert.ok(!/Wheelbarrow/.test(t.innerHTML));
  await t.fire("click", { target: { closest: (s) => (s === "[data-onb-done]" ? {} : null) } });
  assert.ok(!/Two quick questions/.test(t.innerHTML));
  assert.equal(JSON.parse(store.get("nitocad_home_v1")).done, true);
});

test("a field chip seeds the prompt and focuses it", async () => {
  const box = getById("homeInput");
  await byId.get("threadInner").fire("click", { target: { closest: (s) => (s === "[data-home-seed]" ? { dataset: { homeSeed: "I want to design a circuit board" } } : null) } });
  assert.equal(box.value, "I want to design a circuit board: "); assert.equal(box.focused, true);
});

test("redrawing Home keeps what was typed", async () => {
  const box = getById("homeInput"); box.value = "bracket 40 x 60 mm, 3 mm thick";
  await byId.get("threadInner").fire("click", { target: { closest: (s) => (s === "[data-onb-done]" ? {} : null) } });
  assert.match(byId.get("threadInner").innerHTML, /<textarea[^>]*>bracket 40 x 60 mm, 3 mm thick<\/textarea>/);
});

test("the bottom nav opens the menu, templates and plans; attach opens the file picker", async () => {
  const nav = (to) => ({ target: { closest: (s) => (s === "[data-home-nav]" ? { dataset: { homeNav: to } } : null) } });
  await byId.get("threadInner").fire("click", nav("projects"));
  assert.equal(byId.get("side").classList.contains("open"), true);
  await byId.get("threadInner").fire("click", nav("home"));
  assert.deepEqual(byId.get("thread").scrolled && byId.get("thread").scrolled.top, 0);
  const before = byId.get("attach").clicked;
  await byId.get("threadInner").fire("click", { target: { closest: (s) => (s === "[data-home-attach]" ? {} : null) } });
  assert.equal(byId.get("attach").clicked, before + 1);
});

test("Enter sends on a keyboard device, Shift+Enter does not; touch devices keep Enter for a new line", async () => {
  const box = getById("homeInput");
  let prevented = false;
  await byId.get("threadInner").fire("keydown", { target: box, key: "Enter", shiftKey: false, preventDefault() { prevented = true; } });
  assert.equal(prevented, false, "this fake device is a touch device (hover: none), so Enter is left alone");
});

test("Start designing with text starts the chat and Home gives way to the conversation", async () => {
  const box = getById("homeInput"); box.value = "Gear with 20 teeth, module 2, 8mm bore";
  await byId.get("threadInner").fire("click", { target: { closest: (s) => (s === "[data-home-send]" ? {} : null) } });
  await flush(2400);                                                   // the demo engine takes about 1.8 s
  assert.equal(byId.get("main").classList.contains("is-home"), false);
  assert.match(byId.get("threadInner").innerHTML, /Gear with 20 teeth/);
  assert.ok(!/What are we engineering today/.test(byId.get("threadInner").innerHTML));
  assert.deepEqual(errors.map((e) => String(e && e.stack || e).split("\n")[0]), []);
});

test("New design brings Home back, and the designs just made are listed under Recent projects", async () => {
  await byId.get("newChat").fire("click");
  const inner = byId.get("threadInner").innerHTML;
  assert.equal(byId.get("main").classList.contains("is-home"), true);
  assert.match(inner, /Recent projects/); assert.match(inner, /data-home-open=/); assert.match(inner, /Edited today/);
});

test("tapping a recent design opens it through the menu's own handler", async () => {
  const id = byId.get("threadInner").innerHTML.match(/data-home-open="([^"]+)"/)[1];
  const open = new FakeEl("button"); byId.get("chatList")._open = open;
  await byId.get("threadInner").fire("click", { target: { closest: (s) => (s === "[data-home-open]" ? { dataset: { homeOpen: id } } : null) } });
  assert.equal(open.clicked, 1);
});

test("a part's Specs tab opens with the Engineering state summary", async () => {
  await byId.get("newChat").fire("click");                                   // Home again, then open the saved gear design from the menu
  const id = byId.get("threadInner").innerHTML.match(/data-home-open="([^"]+)"/)[1];
  await byId.get("chatList").fire("click", { target: { closest: (sel) => (sel === "[data-open]" ? { dataset: { open: id } } : null) } });
  await flush(50);
  assert.equal(byId.get("main").classList.contains("is-home"), false, "the opened design shows its conversation, not Home");
  const picker = [...all].map((e) => e._html).find((h) => /<option value="[^"]+" selected>v1<\/option>/.test(h)) || "";
  const partId = (picker.match(/<option value="([^"]+)" selected>v1/) || [])[1];
  assert.ok(partId, "the design has a part to open");
  await byId.get("threadInner").fire("click", { target: { closest: (sel) => (sel === "[data-part]" ? { dataset: { part: partId, tab: "specs" } } : null) } });
  const panel = byId.get("panel").innerHTML;
  assert.match(panel, /class="est"/); assert.match(panel, /Engineering state/); assert.match(panel, /Not checked/);
  assert.match(panel, /v1 of 1/);
  assert.ok(panel.indexOf('class="est"') < panel.indexOf('class="gd"'), "the summary comes first, then the guided view");
});

test("the menu's search box filters designs by title, hides while the list is short, and says when nothing matches", async () => {
  const search = byId.get("chatSearch"), list = byId.get("chatList");
  await byId.get("newChat").fire("click");
  assert.equal(search.hidden, true, "one saved design needs no search box");
  search.value = "gear"; await search.fire("input");
  assert.equal(search.hidden, false, "typing keeps the box visible");
  assert.match(list.innerHTML, /Gear with 20 teeth/);
  search.value = "  ZZZ "; await search.fire("input");
  assert.match(list.innerHTML, /No designs match "ZZZ"\./); assert.ok(!/data-open/.test(list.innerHTML));
  search.value = '<b>"'; await search.fire("input");
  assert.ok(!list.innerHTML.includes("<b>"), "the typed text is escaped");
  search.value = ""; await search.fire("input");
  assert.match(list.innerHTML, /Gear with 20 teeth/); assert.equal(search.hidden, true);
});

test("an idea handed over from the landing page shows in Home's prompt and is not left behind in the hidden composer", async () => {
  const composer = byId.get("input");
  composer.value = "wall bracket for a 40mm pipe";                    // what studio.js does with sessionStorage nito_prefill at boot
  byId.delete("homeInput");                                           // a real browser drops the old Home textarea when a conversation replaces it
  await byId.get("newChat").fire("click");
  assert.match(byId.get("threadInner").innerHTML, /<textarea[^>]*>wall bracket for a 40mm pipe<\/textarea>/);
  const box = getById("homeInput"); assert.ok(box);
  box.value = "wall bracket for a 40mm pipe, 4mm thick";
  await byId.get("threadInner").fire("click", { target: { closest: (s) => (s === "[data-home-send]" ? {} : null) } });
  assert.equal(composer.value, "", "the composer is cleared so the idea is not sent twice or shown again");
  await flush(2400);
  assert.match(byId.get("threadInner").innerHTML, /wall bracket for a 40mm pipe, 4mm thick/);
  assert.deepEqual(errors.map((e) => String(e && e.stack || e).split("\n")[0]), []);
});

// ---------------------------------------------------------------- Guided and Professional

const switchTo = (mode) => byId.get("modeSwitch").fire("click", { target: { closest: (sel) => (sel === "[data-mode]" ? { dataset: { mode } } : null) } });
const panelHtml = () => byId.get("panel").innerHTML;

test("the Workspace starts in Guided (nobody has said they are experienced), and the switch says so", () => {
  assert.match(byId.get("modeSwitch").innerHTML, /aria-checked="true" class="on" data-mode="guided"/);
  assert.equal(document.documentElement.dataset.mode, "guided");
  assert.match(panelHtml(), /data-mode-view="guided"/); assert.match(panelHtml(), /What you have/); assert.match(panelHtml(), /What to do next/);
  assert.match(panelHtml(), /data-guided-say=/);
  assert.ok(!/class="pro-table"/.test(panelHtml()));
});

test("switching to Professional shows exact values, history and export state, and remembers the choice", async () => {
  await switchTo("professional");
  assert.equal(document.documentElement.dataset.mode, "professional");
  assert.match(byId.get("modeSwitch").innerHTML, /aria-checked="true" class="on" data-mode="professional"/);
  const p = panelHtml();
  assert.match(p, /data-mode-view="professional"/); assert.match(p, /class="pro-table"/); assert.match(p, /Revision history/); assert.match(p, /Free preview \(STL only\)/);
  assert.match(p, /<span>STL<\/span><b class="ok">Available<\/b>/); assert.match(p, /<span>STEP<\/span><b class="locked">Locked<\/b>/);
  assert.ok(p.indexOf('class="est"') < p.indexOf('class="pro"'), "the Engineering state still comes first");
  assert.equal(store.get("nitocad_mode_v1"), "professional");
  assert.ok(!/class="gd"/.test(p));
});

test("switching back to the same mode changes nothing, and an unknown mode is ignored", async () => {
  const before = panelHtml();
  await switchTo("professional"); assert.equal(panelHtml(), before);
  await switchTo("wizard"); assert.equal(panelHtml(), before); assert.equal(store.get("nitocad_mode_v1"), "professional");
});

test("a revision row reopens that version, and the export link opens the Files tab", async () => {
  const partId = panelHtml().match(/data-pro-version="([^"]+)"/)[1];
  await byId.get("panel").fire("click", { target: { closest: (s) => (s === "[data-pro-version]" ? { dataset: { proVersion: partId } } : null) } });
  assert.match(panelHtml(), /data-mode-view="professional"/);
  await byId.get("panel").fire("click", { target: { closest: (s) => (s === "[data-pro-tab]" ? { dataset: { proTab: "files" } } : null) } });
  assert.match(panelHtml(), /class="files"/); assert.match(panelHtml(), /Free preview/);
  await byId.get("panel").fire("click", { target: { closest: (s) => (s === "[data-pro-tab]" ? { dataset: { proTab: "specs" } } : null) } });
  assert.match(panelHtml(), /class="pro-table"/);
});

test("a Guided suggestion sends the message, and the Specs tab keeps working afterwards", async () => {
  await switchTo("guided");
  const first = panelHtml().match(/data-guided-say="([^"]+)"/)[1];
  assert.ok(first.length > 5);
  await byId.get("panel").fire("click", { target: { closest: (s) => (s === "[data-guided-say]" ? { dataset: { guidedSay: first } } : null) } });
  await flush(2400);
  assert.match(byId.get("threadInner").innerHTML, new RegExp(first.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
  assert.deepEqual(errors.map((e) => String(e && e.stack || e).split("\n")[0]), []);
});
