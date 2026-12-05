// ESM resolve hook: lets analysis.js (which imports "three" through the page's import map) load in plain node with test stand-ins.
export async function resolve(specifier, context, next) {
  if (specifier === "three") return { url: new URL("./stubs/three.mjs", import.meta.url).href, shortCircuit: true };
  if (specifier === "three/addons/controls/OrbitControls.js") return { url: new URL("./stubs/orbit.mjs", import.meta.url).href, shortCircuit: true };
  return next(specifier, context);
}
