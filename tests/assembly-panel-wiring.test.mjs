// node --test tests/assembly-panel-wiring.test.mjs   Static checks that studio.js, studio.html and studio.css agree about the assembly panel.
// The viewer itself needs a browser and WebGL, so this only checks the wiring a typo would break.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const read = (f) => readFileSync(new URL(`../frontend/${f}`, import.meta.url), "utf8");
const js = read("studio.js"), html = read("studio.html"), css = read("studio.css");
const IDS = ["tParts", "cvParts", "apCount", "apShowAll", "apGhost", "apClose", "apList", "apDetail"];

test("every id the panel code looks up is in the page exactly once", () => {
  for (const id of IDS) {
    assert.ok(js.includes(`$("${id}")`), `${id} is not used by studio.js`);
    assert.equal(html.split(`id="${id}"`).length - 1, 1, `${id} must appear once in studio.html`);
  }
});

test("studio.js imports the panel module and the finish lookup it uses", () => {
  assert.match(js, /import \* as Panel from "\.\/assembly-panel\.js"/);
  assert.match(js, /import \{[^}]*\bfinishFor\b[^}]*\} from "\.\/viewer-look\.js"/);
});

test("every Panel function studio.js calls exists in the module", () => {
  const mod = read("assembly-panel.js");
  const used = new Set([...js.matchAll(/Panel\.(\w+)/g)].map((m) => m[1]));
  assert.ok(used.size >= 6);
  for (const name of used) assert.match(mod, new RegExp(`export (const|function) ${name}\\b`), `Panel.${name} is not exported`);
});

test("the data-ap actions the markup emits are the ones the click handlers read", () => {
  const mod = read("assembly-panel.js");
  const emitted = new Set([...mod.matchAll(/data-ap="(\w+)"/g)].map((m) => m[1]));
  const handled = new Set([...js.matchAll(/dataset\.ap === "(\w+)"/g)].map((m) => m[1]));
  assert.deepEqual([...emitted].sort(), ["branch", "clear", "eye", "isolate", "pick"]);
  assert.deepEqual([...handled].sort(), [...emitted].sort());
});

test("the reducer actions studio.js dispatches are ones the reducer knows", () => {
  const mod = read("assembly-panel.js");
  const known = new Set([...mod.matchAll(/case "(\w+)"/g)].map((m) => m[1]));
  const sent = new Set([...js.matchAll(/apDispatch\(\{ type: "(\w+)"/g)].map((m) => m[1]));
  assert.ok(sent.size >= 5);
  for (const t of sent) assert.ok(known.has(t), `the reducer has no "${t}"`);
});

test("the styles the panel markup uses exist", () => {
  for (const cls of [".cv-parts", ".ap-row", ".ap-eye", ".ap-pick", ".ap-sw", ".ap-detail", ".ap-list"]) assert.ok(css.includes(cls), `${cls} is not styled`);
});

test("closing the panel and opening a new part both clear it", () => {
  assert.match(js, /function resetInspect\(\) \{[\s\S]*?apReset\(\);/);
  assert.match(js, /function apClose\(\)[\s\S]*?apReset\(\);/);
});
