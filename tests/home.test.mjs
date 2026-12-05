// node --test tests/home.test.mjs   (Node 22 or newer). Tests the pure Home module that studio.js renders into the thread.
import test from "node:test";
import assert from "node:assert/strict";
import * as H from "../frontend/home.js";

// the app's real esc(): escapes & < > but NOT quotes, so the modules must protect attributes themselves
const esc = (v) => String(v ?? "").replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
const NOW = new Date(2026, 10, 25, 10, 30);                       // Wed 25 Nov 2026, 10:30 local
const at = (daysAgo, h = 12) => new Date(2026, 10, 25 - daysAgo, h).getTime();
const base = (over) => ({ now: NOW, identity: "", onboarding: { done: true, field: null, level: null }, tiers: [], chats: [], typed: "", thumb: (s) => `<svg data-shape="${s}"></svg>`, esc, ...over });

// every attribute name used anywhere in the markup (values are skipped, so text that merely contains "onmouseover=" is fine)
const attrNames = (html) => [...html.matchAll(/<[a-z][^>]*>/gi)].flatMap((tag) => [...tag[0].matchAll(/\s([a-z_:][-\w:.]*)(?:="[^"]*")?/gi)].map((m) => m[1].toLowerCase()));

test("greeting follows the hour", () => {
  const g = (h) => H.greeting(new Date(2026, 10, 25, h));
  assert.deepEqual([g(0), g(4), g(5), g(11), g(12), g(16), g(17), g(23)], ["Hello", "Hello", "Good morning", "Good morning", "Good afternoon", "Good afternoon", "Good evening", "Good evening"]);
});

test("first name comes from an email, never from a wallet address", () => {
  assert.equal(H.firstName("anthony@example.com"), "Anthony");
  assert.equal(H.firstName("ada.lovelace@x.org"), "Ada");
  assert.equal(H.firstName("JOY_12@x.com"), "Joy");
  assert.equal(H.firstName("a@x.com"), "");                        // too short to be a name
  assert.equal(H.firstName("1234@x.com"), "");
  assert.equal(H.firstName("0xAbC123"), ""); assert.equal(H.firstName(null), ""); assert.equal(H.firstName(""), "");
});

test("edited-when reads in days, then dates, with the year only when it differs", () => {
  assert.equal(H.editedWhen(at(0, 8), NOW), "Edited today");
  assert.equal(H.editedWhen(at(1, 23), NOW), "Edited yesterday");
  assert.equal(H.editedWhen(at(3), NOW), "Edited 3 days ago");
  assert.equal(H.editedWhen(at(7), NOW), "Edited Nov 18");
  assert.equal(H.editedWhen(new Date(2025, 11, 31, 12).getTime(), NOW), "Edited Dec 31, 2025");
  assert.equal(H.editedWhen(NOW.getTime() + 3600e3, NOW), "Edited today");   // a clock a little ahead of the server is not "in the future"
});

test("shape comes from the title", () => {
  const s = H.shapeFromTitle;
  assert.deepEqual(["50 mm Stepper Motor Mount", "Spur gear 24T", "Drive shaft", "Box Enclosure", "Garden cart", "L-Bracket", "Something odd", "", null].map(s),
    ["bracket", "gear", "shaft", "box", "assembly", "bracket", "box", "box", "box"]);
});

test("recent projects: only real ones, newest first, at most three, with kind and date", () => {
  const chats = [
    { id: "empty", title: "New design", updatedAt: at(0), messages: [] },
    { id: "a", title: "L-Bracket", updatedAt: at(1), count: 4, messages: [] },
    { id: "b", title: "50 mm Stepper Motor Mount", updatedAt: at(0, 9), messages: [{}] },
    { id: "c", title: "Box Enclosure", updatedAt: at(7), count: 2 },
    { id: "d", title: "Old gear", updatedAt: at(40), count: 1 },
  ];
  const r = H.recentProjects(chats, NOW.getTime(), 3);
  assert.deepEqual(r.map((x) => x.id), ["b", "a", "c"]);
  assert.deepEqual(r[0], { id: "b", title: "50 mm Stepper Motor Mount", shape: "bracket", kind: "Bracket", when: "Edited today" });
  assert.equal(r[2].when, "Edited Nov 18");
  assert.deepEqual(H.recentProjects([], NOW.getTime()), []); assert.deepEqual(H.recentProjects(null, NOW.getTime()), []);
  assert.equal(chats[0].id, "empty", "the input list is not reordered");
});

test("examples follow the chosen field", () => {
  assert.equal(H.examplesFor(null), H.EXAMPLES); assert.equal(H.examplesFor("building"), H.EXAMPLES);
  assert.equal(H.examplesFor("machine"), H.MACHINE_EXAMPLES);
  assert.ok(H.EXAMPLES.length === 4 && H.MACHINE_EXAMPLES.length === 4);
  H.EXAMPLES.concat(H.MACHINE_EXAMPLES).forEach((e) => assert.equal(e.length, 4));
});

// ---------------------------------------------------------------- first-time choices

const memStore = () => { const m = new Map(); return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), raw: m }; };

test("onboarding round-trips, and bad or hostile stored values fall back safely", () => {
  const st = memStore();
  assert.deepEqual(H.readOnboarding(st), { done: false, field: null, level: null });
  H.saveOnboarding(st, { done: true, field: "machine", level: "new" });
  assert.deepEqual(H.readOnboarding(st), { done: true, field: "machine", level: "new" });
  for (const bad of ["not json", "null", "42", '{"done":"yes","field":"<img onerror=x>","level":"god"}', '["x"]']) {
    st.raw.set(H.ONBOARD_KEY, bad);
    const r = H.readOnboarding(st);
    assert.equal(r.done, false); assert.equal(r.field, null); assert.equal(r.level, null);
  }
  assert.doesNotThrow(() => H.saveOnboarding({ setItem() { throw new Error("private mode"); } }, { done: true }));
  assert.deepEqual(H.readOnboarding({ getItem() { throw new Error("blocked"); } }), { done: false, field: null, level: null });
});

// ---------------------------------------------------------------- the HTML

test("home shows the greeting with a name, the prompt, examples, fields and the nav", () => {
  const html = H.homeHtml(base({ identity: "anthony@example.com" }));
  assert.match(html, /Good morning, Anthony\./); assert.match(html, /What are we engineering today\?/);
  assert.match(html, /<textarea id="homeInput"/); assert.match(html, /data-home-send>Start designing/); assert.match(html, /data-home-attach>Attach a file/);
  assert.equal((html.match(/data-say="/g) || []).length, 4);
  assert.equal((html.match(/data-home-seed="/g) || []).length, 5);
  assert.deepEqual([...html.matchAll(/data-home-nav="(\w+)"/g)].map((m) => m[1]).filter((v, i, a) => a.indexOf(v) === i).sort(), ["credits", "home", "projects", "templates"]);
  assert.match(html, /data-shape="bracket"/); assert.match(html, /Previews and changes are free/);
  assert.ok(!/credit balance|786/i.test(html), "no invented credit balance");
});

test("without a name the greeting stands alone", () => {
  assert.match(H.homeHtml(base({ identity: "0xAbC" })), /<h1>Good morning\.<\/h1>/);
});

test("everything from outside is escaped", () => {
  const evil = '<img src=x onerror=alert(1)>"';
  const html = H.homeHtml(base({ identity: evil + "@x.com", typed: evil, chats: [{ id: evil, title: evil, updatedAt: at(0), count: 1 }],
    tiers: [{ id: evil, label: evil, on: true, usable: true, meta: evil }] }));
  assert.ok(!html.includes("<img src=x"), "no raw markup got through");
  assert.ok(!html.includes('onerror=alert(1)>"'), "no unescaped quote either");
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;&quot;/);
});

test("typed text survives a redraw", () => {
  assert.match(H.homeHtml(base({ typed: "gear with 24 teeth\nand a keyway" })), /<textarea[^>]*>gear with 24 teeth\nand a keyway<\/textarea>/);
});

test("the onboarding card shows until it is done, remembers choices and personalises", () => {
  const fresh = H.homeHtml(base({ onboarding: { done: false, field: null, level: null } }));
  assert.match(fresh, /Two quick questions/); assert.equal((fresh.match(/data-onb-field=/g) || []).length, 5); assert.equal((fresh.match(/data-onb-level=/g) || []).length, 3);
  assert.equal((fresh.match(/data-onb-done/g) || []).length, 2);                                 // Skip and Done
  const chosen = H.homeHtml(base({ onboarding: { done: false, field: "machine", level: "new" } }));
  assert.match(chosen, /data-onb-field="machine"[^>]*>/); assert.match(chosen, /class="chip on" aria-pressed="true" data-onb-field="machine"/);
  assert.match(chosen, /Wheelbarrow/); assert.match(chosen, /New to CAD\? Just say what it should do/);
  const done = H.homeHtml(base({ onboarding: { done: true, field: "machine", level: "expert" } }));
  assert.ok(!/Two quick questions/.test(done));
  assert.match(done, /Wheelbarrow/); assert.match(done, /Be as exact as you like/);                // choices still personalise after it is dismissed
});

test("AI chips show the app's own classes, mark the current one and disable the unavailable", () => {
  const tiers = [{ id: "basic", label: "Standard", on: true, usable: true, meta: "" }, { id: "plus", label: "Expert", on: false, usable: true, meta: "12 left today" }, { id: "advanced", label: "Expert Max", on: false, usable: false, meta: "Max" }];
  const html = H.homeHtml(base({ tiers }));
  assert.match(html, /role="radio" aria-checked="true" class="chip on" data-home-tier="basic">Standard/);
  assert.match(html, /data-home-tier="plus">Expert<small> 12 left today<\/small>/);
  assert.match(html, /class="chip off" data-home-tier="advanced" aria-disabled="true">Expert Max/);
  assert.ok(!/deepseek|qwen|gpt|claude/i.test(html), "providers are not named");
  assert.ok(!/home-tiers/.test(H.homeHtml(base({ tiers: [] }))), "no AI row until the AI list has loaded");
});

test("recent projects render as openable rows, or a plain empty note", () => {
  const html = H.homeHtml(base({ chats: [{ id: "c1", title: "L-Bracket", updatedAt: at(1), count: 3 }] }));
  assert.match(html, /data-home-open="c1"/); assert.match(html, /L-Bracket/); assert.match(html, /Bracket &middot; Edited yesterday/); assert.match(html, /View all/);
  const none = H.homeHtml(base());
  assert.match(none, /Your designs will show up here/); assert.ok(!/View all/.test(none)); assert.ok(!/data-home-open/.test(none));
});

test("every data-home-* action in the markup is one studio.js handles", async () => {
  const fs = await import("node:fs");
  const studio = fs.readFileSync(new URL("../frontend/studio.js", import.meta.url), "utf8");
  const html = H.homeHtml(base({ onboarding: { done: false, field: null, level: null }, tiers: [{ id: "t", label: "T", on: true, usable: true, meta: "" }], chats: [{ id: "c", title: "x", updatedAt: at(0), count: 1 }] }));
  const used = new Set([...html.matchAll(/ (data-(?:home|onb)-[a-z]+)/g)].map((m) => m[1]));
  assert.ok(used.size >= 8, [...used].join());
  for (const attr of used) assert.ok(studio.includes(`[${attr}]`), attr + " has a handler in studio.js");
});

test("a quote in outside data cannot break out of an attribute (the app's esc does not escape quotes)", () => {
  const evil = 'x" onmouseover="alert(1)';
  const html = H.homeHtml(base({ chats: [{ id: evil, title: "t", updatedAt: at(0), count: 1 }], tiers: [{ id: evil, label: "T", on: true, usable: true, meta: "" }] }));
  assert.ok(!attrNames(html).some((n) => n.startsWith("on")), "no tag gained an event attribute");
  assert.match(html, /data-home-open="x&quot; onmouseover=&quot;alert\(1\)"/); assert.match(html, /data-home-tier="x&quot; onmouseover=&quot;alert\(1\)"/);
});
