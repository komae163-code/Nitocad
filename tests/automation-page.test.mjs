// The automation page: registration, script order, and the rules that keep outside text from becoming markup.
//   node --test tests/automation-page.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const fe = path.join(path.dirname(fileURLToPath(import.meta.url)), "../frontend");
const page = fs.readFileSync(path.join(fe, "automation.html"), "utf8");
const js = fs.readFileSync(path.join(fe, "automation.js"), "utf8");
const studio = fs.readFileSync(path.join(fe, "studio.js"), "utf8");
const studioHtml = fs.readFileSync(path.join(fe, "studio.html"), "utf8");

test("registered in the Workspace under the label the button shows", () => {
  assert.match(studio, /automation: \["Automation", "automation\.html"\]/);
  assert.match(studioHtml, /data-tool="automation">Automation</);
});

test("scripts load in an order that works: config, auth, core, page", () => {
  const order = ["config.js", "auth.js", "automation-core.js", 'src="automation.js"'].map((s) => page.indexOf(s));
  assert.ok(order.every((i) => i > 0) && order.every((v, i) => i === 0 || v > order[i - 1]), String(order));
});

test("outside text is never put into the page as markup", () => {
  assert.ok(!/innerHTML|outerHTML|insertAdjacentHTML|document\.write/.test(js), "automation.js builds the page with textContent only");
});

test("every element id the script reads exists in the page", () => {
  const ids = new Set([...page.matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]));
  const used = [...js.matchAll(/\$\("([^"]+)"\)/g)].map((m) => m[1]);
  assert.ok(used.length > 15);
  for (const id of used) assert.ok(ids.has(id), "missing #" + id);
});

test("tool page rules: standalone visit goes into the Workspace, noindex, nothing loads from outside but fonts", () => {
  assert.match(page, /studio\.html#tool="\+n/);
  assert.match(page, /name="robots" content="noindex/);
  const external = [...page.matchAll(/(?:src|href)="(https?:\/\/[^"]+)"/g)].map((m) => m[1]).filter((u) => !/fonts\.(googleapis|gstatic)\.com/.test(u));
  assert.deepEqual(external, []);
});

test("the page says finished is not validated, and has no 'AI' wording", () => {
  assert.match(page, /Finished is not the same as checked/);
  assert.ok(!/\bAI\b/.test(page.replace(/<script[\s\S]*?<\/script>/g, "")));
});
