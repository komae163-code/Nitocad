// The Workspace opens tools from a list in studio.js and a button in studio.html: keep the two, and the pages, in step.
//   node --test tests/studio-registration.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const fe = path.join(path.dirname(fileURLToPath(import.meta.url)), "../frontend");
const js = fs.readFileSync(path.join(fe, "studio.js"), "utf8");
const html = fs.readFileSync(path.join(fe, "studio.html"), "utf8");
const tools = Object.fromEntries([...js.match(/const TOOLS = \{(.*?)\};/s)[1].matchAll(/(\w+):\s*\["([^"]+)",\s*"([^"]+)"\]/g)].map((m) => [m[1], { title: m[2], file: m[3] }]));
const buttons = [...html.matchAll(/data-tool="(\w+)">([^<]+)</g)].map((m) => ({ key: m[1], label: m[2] }));

test("every side-menu tool button has a TOOLS entry and the other way round", () => {
  assert.deepEqual(buttons.map((b) => b.key).sort(), Object.keys(tools).sort());
});

test("every tool page exists, redirects to its own #tool= name, and is noindex", () => {
  for (const [key, t] of Object.entries(tools)) {
    const file = path.join(fe, t.file);
    assert.ok(fs.existsSync(file), t.file + " exists");
    const page = fs.readFileSync(file, "utf8");
    assert.equal(t.file.replace(".html", ""), key, key + ": the redirect script derives the tool name from the file name");
    assert.match(page, /studio\.html#tool="\+n/, key + " sends a standalone visit into the Workspace");
    assert.match(page, /name="robots" content="noindex/, key + " is noindex");
  }
});

test("the stress analysis tool is registered with the label the button shows", () => {
  assert.equal(tools.analysis.file, "analysis.html");
  assert.equal(tools.analysis.title, "Stress analysis");
  assert.equal(buttons.find((b) => b.key === "analysis").label, "Stress analysis");
});

test("analysis.html loads its scripts in an order that works", () => {
  const page = fs.readFileSync(path.join(fe, "analysis.html"), "utf8");
  const order = ["config.js", "auth.js", "analysis-core.js", 'type="importmap"', 'src="analysis.js"'].map((s) => page.indexOf(s));
  assert.ok(order.every((i) => i > 0) && order.every((v, i) => i === 0 || v > order[i - 1]), "config, auth, core, import map, module in that order: " + order);
  assert.match(page, /three@0\.180\.0/, "the same three.js version as the Workspace");
  assert.match(fs.readFileSync(path.join(fe, "studio.html"), "utf8"), /three@0\.180\.0/);
});

test("the Learn page: every Try it button carries a real prompt, nothing loads from outside, and it hands off through nito_prefill", () => {
  const page = fs.readFileSync(path.join(fe, "learn.html"), "utf8");
  const prompts = [...page.matchAll(/data-try="([^"]+)"/g)].map((m) => m[1]);
  assert.ok(prompts.length >= 3);
  prompts.forEach((p) => { assert.ok(p.length > 15 && p.length < 300, p); assert.ok(!/[<>"]/.test(p)); });
  assert.match(page, /sessionStorage\.setItem\("nito_prefill"/);
  assert.equal((page.match(/<details class="lesson"/g) || []).length, 7);
  const external = [...page.matchAll(/(?:src|href)="(https?:\/\/[^"]+)"/g)].map((m) => m[1]).filter((u) => !/fonts\.(googleapis|gstatic)\.com/.test(u));
  assert.deepEqual(external, []);
  assert.equal(tools.learn.file, "learn.html");
  assert.match(fs.readFileSync(path.join(fe, "studio.js"), "utf8"), /nito_prefill/, "the Workspace reads the same key");
});

test("pricing explains itself when no paid plan can be bought", () => {
  const page = fs.readFileSync(path.join(fe, "pricing.html"), "utf8");
  assert.match(page, /id="planNote"[^>]*hidden/);
  assert.match(page, /known\.every\(function \(p\) \{ return !data\.plans\[p\]\.available; \}\)/);
  assert.match(page, /Paid plans are not open for purchase yet\. What is free today still works\./);
  assert.ok(page.indexOf('id="planNote"') < page.indexOf('id="msg"'));
});
