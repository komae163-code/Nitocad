// Test stand-in for three.js: records what the page asks it to draw. It draws nothing.
export const log = { meshes: [], renders: 0 };
const vec = () => ({ x: 0, y: 0, z: 0, set(x, y, z) { this.x = x; this.y = y; this.z = z; }, copy(o) { this.x = o.x; this.y = o.y; this.z = o.z; } });
export class WebGLRenderer { constructor(o) { this.o = o; } setPixelRatio() {} setSize(w, h) { this.size = [w, h]; } render() { log.renders++; } }
export class Scene { constructor() { this.children = []; } add(o) { this.children.push(o); } remove(o) { this.children = this.children.filter((c) => c !== o); } }
export class Color { constructor(c) { this.c = c; } }
export class PerspectiveCamera { constructor(fov) { this.fov = fov; this.up = vec(); this.position = vec(); } updateProjectionMatrix() {} }
export class HemisphereLight {}
export class DirectionalLight { constructor() { this.position = vec(); } }
export class BufferAttribute { constructor(array, itemSize) { this.array = array; this.itemSize = itemSize; } }
export class BufferGeometry {
  constructor() { this.attributes = {}; }
  setAttribute(n, a) { this.attributes[n] = a; } setIndex(a) { this.index = a; }
  computeVertexNormals() {} dispose() {}
  computeBoundingSphere() {
    const p = this.attributes.position.array; let lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    for (let i = 0; i < p.length; i += 3) for (let a = 0; a < 3; a++) { lo[a] = Math.min(lo[a], p[i + a]); hi[a] = Math.max(hi[a], p[i + a]); }
    this.boundingSphere = { center: { x: (lo[0] + hi[0]) / 2, y: (lo[1] + hi[1]) / 2, z: (lo[2] + hi[2]) / 2 }, radius: Math.max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) / 2 || 1 };
  }
}
export class MeshStandardMaterial { constructor(o) { this.o = o; } dispose() {} }
export class Mesh { constructor(g, m) { this.geometry = g; this.material = m; log.meshes.push(this); } }
export const DoubleSide = 2;
export const MathUtils = { degToRad: (d) => (d * Math.PI) / 180 };
