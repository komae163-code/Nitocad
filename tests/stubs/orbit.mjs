export class OrbitControls {
  constructor(camera, dom) { this.camera = camera; this.dom = dom; this.target = { x: 0, y: 0, z: 0, copy(o) { this.x = o.x; this.y = o.y; this.z = o.z; } }; this.l = {}; }
  addEventListener(t, f) { this.l[t] = f; } update() {}
}
