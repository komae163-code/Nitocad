// node --test tests/inspector.test.mjs   Tests the pure "Engineering state" summary shown at the top of the Specs tab.
import test from "node:test";
import assert from "node:assert/strict";
import * as I from "../frontend/inspector.js";

const esc = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const rep = (...statuses) => ({ checks: statuses.map((status) => ({ status })) });
const ctx = { versionIndex: 1, versionCount: 3, processLabels: { cnc: "CNC", fdm: "FDM print" } };
const st = (part, c = ctx) => I.engineeringState(part, c);

test("a version nobody has measured says so, and never claims anything", () => {
  const s = st({ partType: "bracket" });
  assert.equal(s.state, "unknown"); assert.equal(s.label, "Not checked"); assert.equal(s.cls, "nc");
  assert.deepEqual(s.rows, [["Version", "v2 of 3"], ["Files", "Free preview (STL only)"], ["Requirements", "None added"], ["Manufacturability", "Not run"]]);
});

test("missing or odd inputs never throw", () => {
  for (const part of [undefined, null, {}, { reqResults: "x", checks: 5 }, { reqResults: [null, undefined], checks: { cnc: null, fdm: { checks: "no" } } }]) {
    assert.doesNotThrow(() => st(part, undefined));
    assert.equal(st(part, undefined).state, "unknown");
  }
  assert.ok(!st({}, {}).rows.some((r) => r[0] === "Version"), "no version row without a version count");
});

test("a broken requirement outranks everything else", () => {
  const s = st({ reqResults: [{ status: "pass" }, { status: "fail" }, { status: "unknown" }], checks: { cnc: rep("pass", "pass") }, paid: true });
  assert.equal(s.state, "fail"); assert.equal(s.cls, "bad");
  assert.deepEqual(s.rows.find((r) => r[0] === "Requirements"), ["Requirements", "1 met, 1 broken, 1 not measured"]);
  assert.deepEqual(s.rows.find((r) => r[0] === "Files"), ["Files", "Generated"]);
});

test("a failing check is a problem and a warning is a review", () => {
  assert.equal(st({ checks: { cnc: rep("pass", "fail", "warn") } }).state, "fail");
  const r = st({ checks: { cnc: rep("pass", "warn", "not_checked"), fdm: rep("pass") } });
  assert.equal(r.state, "review");
  assert.deepEqual(r.rows.filter((x) => /check$/.test(x[0])), [["CNC check", "1 to review, 1 OK, 1 not checked"], ["FDM print check", "1 OK"]]);
});

test("everything measured and fine is the only thing that reads as 'meets what was checked'", () => {
  const ok = st({ reqResults: [{ status: "pass" }, { status: "pass" }], checks: { cnc: rep("pass", "pass") } });
  assert.equal(ok.state, "pass"); assert.equal(ok.label, "Meets what was checked"); assert.match(ok.note, /not a certification/);
  assert.equal(st({ reqResults: [{ status: "pass" }] }).state, "pass");
  assert.equal(st({ checks: { cnc: rep("pass") } }).state, "pass");
});

test("anything unmeasured keeps it at 'partly checked', and nothing but unmeasured stays 'not checked'", () => {
  assert.equal(st({ reqResults: [{ status: "pass" }, { status: "unknown" }] }).state, "partial");
  assert.equal(st({ checks: { cnc: rep("pass", "not_checked") } }).state, "partial");
  assert.equal(st({ reqResults: [{ status: "unknown" }, { status: "unknown" }] }).state, "unknown");
  assert.equal(st({ checks: { cnc: rep("not_checked", "not_checked") } }).state, "unknown");
  assert.equal(st({ checks: { cnc: rep() } }).state, "unknown");                       // a report with no findings proves nothing
});

test("counts are exposed for callers that want them", () => {
  const s = st({ reqResults: [{ status: "pass" }, { status: "fail" }], checks: { cnc: rep("fail", "warn", "pass", "not_checked") } });
  assert.deepEqual(s.counts, { reqPass: 1, reqFail: 1, reqUnknown: 0, chkFail: 1, chkWarn: 1, chkPass: 1, chkNot: 1 });
});

test("the card is escaped and carries the state for styling", () => {
  const evil = '<img src=x onerror=alert(1)>';
  const html = I.stateHtml(st({ checks: { [evil]: rep("pass") } }), esc);
  assert.ok(!html.includes("<img src=x")); assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.match(html, /data-state="pass"/); assert.match(html, /class="chk-tag ok">Meets what was checked/); assert.match(html, /Engineering state/);
  assert.match(I.stateHtml(st({}), esc), /class="chk-tag nc">Not checked/);
});

test("every state has a label, a style class that exists in the app and a note", () => {
  for (const k of ["unknown", "partial", "pass", "review", "fail"]) {
    assert.ok(I.STATE[k].label && I.STATE[k].note && ["nc", "info", "ok", "warn", "bad"].includes(I.STATE[k].cls), k);
  }
});
