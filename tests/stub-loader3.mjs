// ESM hooks for running the real studio.js in node: every three.js import becomes a harmless stand-in.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
const fe = path.join(path.dirname(fileURLToPath(import.meta.url)), "../frontend");
const names = new Set();
for (const f of ["studio.js", "viewer-look.js", "mesh-measure.js"]) {
  const t = fs.readFileSync(path.join(fe, f), "utf8");
  for (const m of t.matchAll(/THREE\.([A-Za-z0-9_]+)/g)) names.add(m[1]);
  for (const m of t.matchAll(/import\s*\{([^}]+)\}\s*from\s*"three"/g)) m[1].split(",").forEach((n) => names.add(n.trim()));
}
const generic = `const chain = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => 0 : k === "then" ? undefined : chain()), apply: () => chain(), construct: () => chain(), set: () => true });
export default class Generic { constructor() { return new Proxy(this, { get: (t, k) => (k in t ? t[k] : k === Symbol.toPrimitive ? () => 0 : k === "then" ? undefined : chain()), set: (t, k, v) => { t[k] = v; return true; } }); } }\n`;
const SOURCES = {
  "stub:three": `import G from "stub:generic";\n` + [...names].filter((n) => !["MathUtils"].includes(n)).map((n) => `export const ${n} = G;`).join("\n") +
    `\nexport const MathUtils = { degToRad: (d) => d * Math.PI / 180, radToDeg: (r) => r * 180 / Math.PI, clamp: (v, a, b) => Math.min(b, Math.max(a, v)), lerp: (a, b, t) => a + (b - a) * t };\n`,
  "stub:generic": generic,
  "stub:addon": `import G from "stub:generic";\nexport const OrbitControls = G, STLLoader = G, RoomEnvironment = G;\nexport const toCreasedNormals = (g) => g;\n`,
};
export async function resolve(spec, ctx, next) {
  if (spec === "three") return { url: "stub:three", shortCircuit: true };
  if (spec.startsWith("three/addons/")) return { url: "stub:addon", shortCircuit: true };
  if (spec === "stub:generic") return { url: "stub:generic", shortCircuit: true };
  return next(spec, ctx);
}
export async function load(url, ctx, next) {
  if (SOURCES[url]) return { format: "module", source: SOURCES[url], shortCircuit: true };
  return next(url, ctx);
}
