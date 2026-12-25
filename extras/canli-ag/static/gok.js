// Everything that is drawn in space: planets, moons, rings, stars, nebulae, link ribbons. The surfaces are computed
// in shaders from a number derived from the note's path, so a note always looks the same and no image is needed.
import * as THREE from './three/three.module.min.js';

export const dice = (seed) => () => (seed = seed * 48271 % 2147483647) / 2147483647;
// The noise is read from a small volume. Computing it in the shader made Windows compile for 14 seconds.
const CELLS = 16, FINE = 4;
function volume() {
  const random = dice(4177), n = CELLS * FINE, grid = Float32Array.from({ length: CELLS ** 3 }, random), data = new Uint16Array(n ** 3);
  const at = (x, y, z) => grid[((z % CELLS) * CELLS + (y % CELLS)) * CELLS + (x % CELLS)], mix = (p, q, t) => p + (q - p) * t;
  const step = Array.from({ length: n }, (_, k) => { const t = (k % FINE) / FINE; return [Math.floor(k / FINE), t * t * (3 - 2 * t)]; });
  let k = 0;
  for (const [z, w] of step) for (const [y, v] of step) for (const [x, u] of step) {
    data[k++] = THREE.DataUtils.toHalfFloat(mix(
      mix(mix(at(x, y, z), at(x + 1, y, z), u), mix(at(x, y + 1, z), at(x + 1, y + 1, z), u), v),
      mix(mix(at(x, y, z + 1), at(x + 1, y, z + 1), u), mix(at(x, y + 1, z + 1), at(x + 1, y + 1, z + 1), u), v), w));
  }
  const texture = new THREE.Data3DTexture(data, n, n, n);
  Object.assign(texture, { format: THREE.RedFormat, type: THREE.HalfFloatType, minFilter: THREE.LinearFilter, magFilter: THREE.LinearFilter, wrapS: THREE.RepeatWrapping, wrapT: THREE.RepeatWrapping, wrapR: THREE.RepeatWrapping, needsUpdate: true });
  return texture;
}
const NOISE = `
  uniform highp sampler3D noiseMap;
  float noise(vec3 x) { return textureLod(noiseMap, x / ${CELLS}.0, 0.0).r; }
  float fbm(vec3 p) { return noise(p) * 0.5 + noise(p * 2.1 + 3.1) * 0.27 + noise(p * 4.3 + 7.7) * 0.15 + noise(p * 8.9 + 1.3) * 0.08; }`;
const PASS = `
  attribute vec3 tone, sun, heat, look; varying vec3 vNormal, vLocal, vPlace, vTone, vSun, vHeat, vLook;
  void pass(vec4 place) { vNormal = normalize(mat3(instanceMatrix) * normal); vLocal = normal; vPlace = place.xyz; vTone = tone; vSun = sun; vHeat = heat; vLook = look; }`;
const TAKE = 'uniform vec3 space; uniform float clock; varying vec3 vNormal, vLocal, vPlace, vTone, vSun, vHeat, vLook;';

export function createGfx(renderer) {
  const shared = { space: { value: new THREE.Color() }, view: { value: new THREE.Vector2(1, 1) }, ratio: { value: 1 }, clock: { value: 0 }, noiseMap: { value: volume() } };
  const instanced = (shape, count, material) => {
    const size = Math.max(1, count);
    for (const name of ['tone', 'sun', 'heat', 'look']) shape.setAttribute(name, new THREE.InstancedBufferAttribute(new Float32Array(size * 3), 3));
    const mesh = new THREE.InstancedMesh(shape, material, size);
    mesh.count = count; mesh.frustumCulled = false;
    return mesh;
  };

  /** Many lit bodies in one draw call. look = surface seed, visibility, strength of a live event. */
  function bodies(count, detail, moon) {
    return instanced(new THREE.SphereGeometry(1, detail, Math.round(detail * 0.6)), count, new THREE.ShaderMaterial({
      uniforms: shared,
      vertexShader: `${PASS} void main() { vec4 place = modelMatrix * instanceMatrix * vec4(position, 1.0); pass(place); gl_Position = projectionMatrix * viewMatrix * place; }`,
      fragmentShader: `${NOISE} ${TAKE}
        float relief(vec3 p, float kind) {
          if (kind < 0.5) { float pit = noise(p * 2.7); return fbm(p * 1.7) + 0.2 * (smoothstep(0.52, 0.66, pit) - 1.7 * smoothstep(0.64, 0.8, pit)); }
          if (kind < 1.5) return fbm(p * 1.15 + 0.7 * fbm(p * 2.2));
          float crack = abs(noise(p * 2.2 + 1.4 * fbm(p)) - 0.5);
          return fbm(p * 1.5) - 0.3 * (1.0 - smoothstep(0.0, 0.07, crack));
        }
        void main() {
          vec3 n = normalize(vNormal), l = normalize(vSun - vPlace), v = normalize(cameraPosition - vPlace);
          float seed = vLook.x, kind = ${moon ? '0.0' : 'floor(fract(seed * 7.31) * 4.0)'}, spin = clock * (0.05 + 0.07 * fract(seed * 3.7)), cs = cos(spin), sn = sin(spin);
          vec3 q = vec3(vLocal.x * cs - vLocal.z * sn, vLocal.y, vLocal.x * sn + vLocal.z * cs), p = q * 2.1 + seed * 31.0;
          float h, wet = 0.0, bump = 0.5; vec3 base;
          if (kind < 0.5) {                          // rock with craters
            h = relief(p, kind);
            base = mix(vTone * 0.34, vTone * 1.12, smoothstep(0.22, 0.74, h)); bump = 0.55;
          } else if (kind < 1.5) {                   // land, sea, ice caps and clouds
            h = relief(p, kind);
            float land = smoothstep(0.5, 0.545, h), cap = smoothstep(0.8, 0.88, abs(q.y) + 0.16 * (noise(p * 3.0) - 0.5));
            base = mix(mix(vTone * 0.16, vec3(0.03, 0.09, 0.17), 0.65), mix(vTone * 0.62, vTone * 1.15, smoothstep(0.55, 0.75, h)), land);
            base = mix(base, vec3(0.86, 0.9, 0.95), cap);
            float cloud = smoothstep(0.5, 0.72, fbm(vec3(q.x, q.y * 1.7, q.z) * 2.6 + seed * 11.0 + clock * 0.012));
            base = mix(base, vec3(0.9, 0.92, 0.95), cloud * 0.72); wet = (1.0 - land) * (1.0 - cap) * (1.0 - cloud); bump = 0.5 * land * (1.0 - cloud);
          } else if (kind < 2.5) {                   // gas giant: bands and one storm
            float swirl = fbm(vec3(q.x * 1.6, q.y * 5.0, q.z * 1.6) + seed * 9.0);
            h = 0.5 + 0.34 * sin(q.y * 11.0 + swirl * 4.6 + seed * 6.0) + 0.16 * sin(q.y * 27.0 + swirl * 7.0);
            vec3 eye = normalize(vec3(cos(seed * 40.0), -0.32, sin(seed * 40.0)));
            float storm = smoothstep(0.972, 0.992, dot(normalize(q * vec3(1.0, 1.7, 1.0)), normalize(eye * vec3(1.0, 1.7, 1.0))));
            base = mix(vTone * 0.46, mix(vTone, vec3(1.0, 0.94, 0.86), 0.25), h);
            base = mix(base, vTone * vec3(1.05, 0.74, 0.58), storm * 0.6); bump = 0.0;
          } else {                                   // ice with cracks
            h = relief(p, kind);
            base = mix(vTone * 0.5, mix(vTone, vec3(0.86, 0.93, 1.0), 0.6), smoothstep(0.12, 0.66, h)); bump = 0.35;
          }
          // Relief from the height, faded out when the planet is only a few pixels wide.
          vec3 m = n; bump *= 1.0 - smoothstep(0.015, 0.06, length(fwidth(vLocal)));
          if (bump > 0.01) {
            const vec2 e = vec2(0.035, 0.0);
            vec3 g = (vec3(relief(p + e.xyy, kind), relief(p + e.yxy, kind), relief(p + e.yyx, kind)) - h) / e.x;
            g = vec3(g.x * cs + g.z * sn, g.y, -g.x * sn + g.z * cs);
            m = normalize(n - bump * (g - dot(g, n) * n));
          }
          float day = smoothstep(-0.12, 0.55, dot(m, l)), rim = pow(1.0 - max(dot(n, v), 0.0), 3.5);
          vec3 c = base * (0.12 + 0.92 * day) + vTone * rim * (0.1 + 0.35 * day);
          c += vec3(1.0, 0.95, 0.86) * wet * day * pow(max(dot(reflect(-l, n), v), 0.0), 26.0) * 0.7;
          c = mix(c, vHeat * (0.5 + 0.7 * h) + vHeat * rim, vLook.z);
          gl_FragColor = vec4(mix(space, c, vLook.y), 1.0);
          #include <colorspace_fragment>
        }`,
    }));
  }
  /** A thin lit atmosphere around the same planets. */
  function air(planets) {
    const shape = new THREE.SphereGeometry(1, 36, 22), from = planets.geometry.attributes;
    for (const name of ['tone', 'sun', 'heat', 'look']) shape.setAttribute(name, from[name]);
    const mesh = new THREE.InstancedMesh(shape, new THREE.ShaderMaterial({
      uniforms: shared, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      vertexShader: `${PASS} void main() { vec4 place = modelMatrix * instanceMatrix * vec4(position * 1.17, 1.0); pass(place); gl_Position = projectionMatrix * viewMatrix * place; }`,
      fragmentShader: `${TAKE}
        void main() {
          vec3 n = normalize(vNormal), v = normalize(cameraPosition - vPlace);
          float f = max(dot(n, v), 0.0), day = smoothstep(-0.35, 0.6, dot(n, normalize(vSun - vPlace)));
          float thick = floor(fract(vLook.x * 7.31) * 4.0) < 0.5 ? 0.25 : 1.0, a = pow(1.0 - f, 2.4) * smoothstep(0.0, 0.5, f);
          vec3 c = mix(mix(vTone, vec3(0.5, 0.72, 1.0), 0.62) * day * thick, vHeat, vLook.z);
          gl_FragColor = vec4(c * a * vLook.y, 1.0);
          #include <colorspace_fragment>
        }`,
    }), planets.instanceMatrix.count);
    mesh.instanceMatrix = planets.instanceMatrix; mesh.count = planets.count; mesh.frustumCulled = false;
    return mesh;
  }
  /** Flat rings with gaps; the planet's shadow falls across them. */
  function hoops(count) {
    return instanced(new THREE.RingGeometry(1.42, 2.35, 96, 1), count, new THREE.ShaderMaterial({
      uniforms: shared, transparent: true, depthWrite: false, side: THREE.DoubleSide,
      vertexShader: `${PASS} varying float vRadius, vSize; varying vec3 vMiddle;
        void main() { vec4 place = modelMatrix * instanceMatrix * vec4(position, 1.0); pass(place); vRadius = length(position.xy); vSize = length(instanceMatrix[0].xyz); vMiddle = instanceMatrix[3].xyz; gl_Position = projectionMatrix * viewMatrix * place; }`,
      fragmentShader: `${NOISE} ${TAKE} varying float vRadius, vSize; varying vec3 vMiddle;
        void main() {
          float t = (vRadius - 1.42) / 0.93, grain = 0.45 + 0.55 * noise(vec3(vRadius * 22.0 + vLook.x * 50.0, 0.5, 0.5));
          float a = grain * smoothstep(0.0, 0.1, t) * (1.0 - smoothstep(0.88, 1.0, t)) * (1.0 - 0.85 * (smoothstep(0.52, 0.56, t) - smoothstep(0.62, 0.66, t)));
          vec3 l = normalize(vSun - vMiddle), p = vPlace - vMiddle; float along = dot(p, l);
          float shade = along < 0.0 ? smoothstep(0.86, 1.06, length(p - l * along) / vSize) : 1.0;
          vec3 c = mix(mix(vTone, vec3(0.95, 0.92, 0.88), 0.45) * (0.14 + 0.8 * shade), vHeat, vLook.z);
          gl_FragColor = vec4(mix(space, c, vLook.y), a * 0.8 * (0.25 + 0.75 * vLook.y));
          #include <colorspace_fragment>
        }`,
    }));
  }

  // Stars -----------------------------------------------------------------------
  function star(tint, radius) {
    const uniforms = { ...shared, tint: { value: new THREE.Color(tint) }, level: { value: 1 }, seed: { value: radius * 9.7 }, size: { value: radius * 5.5 } };
    const body = new THREE.Mesh(new THREE.SphereGeometry(radius, 48, 30), new THREE.ShaderMaterial({
      uniforms,
      vertexShader: 'varying vec3 vNormal, vPlace; void main() { vNormal = normal; vec4 p = modelMatrix * vec4(position, 1.0); vPlace = p.xyz; gl_Position = projectionMatrix * viewMatrix * p; }',
      fragmentShader: `${NOISE}
        uniform vec3 space, tint; uniform float level, seed, clock; varying vec3 vNormal, vPlace;
        void main() {
          float face = max(dot(normalize(vNormal), normalize(cameraPosition - vPlace)), 0.0), t = clock * 0.05;
          vec3 p = vNormal * 2.4 + seed;
          float warp = fbm(p + vec3(t, -t, t * 0.6)), grain = fbm(p * 2.7 + warp * 2.4 - t * 1.4), cell = noise(p * 9.0 + warp * 3.0 + t * 4.0);
          float heat = 0.5 * grain + 0.28 * warp + 0.22 * cell;
          vec3 c = mix(tint * tint * 0.55, tint * 0.95, smoothstep(0.3, 0.5, heat));
          c = mix(c, mix(tint, vec3(1.0), 0.6), smoothstep(0.5, 0.68, heat) * 0.85);
          c *= 0.62 + 0.5 * pow(face, 0.45); c += tint * pow(1.0 - face, 3.0) * 0.55;
          gl_FragColor = vec4(mix(space, c, level), 1.0);
          #include <colorspace_fragment>
        }`,
    }));
    const corona = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), new THREE.ShaderMaterial({
      uniforms, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      vertexShader: 'uniform float size; varying vec2 vAt; void main() { vAt = position.xy; vec4 p = modelViewMatrix * vec4(0.0, 0.0, 0.0, 1.0); p.xy += position.xy * size; gl_Position = projectionMatrix * p; }',
      fragmentShader: `${NOISE}
        uniform vec3 tint; uniform float level, seed, clock; varying vec2 vAt;
        void main() {
          float d = length(vAt), e = clamp((d - 0.175) / 0.825, 0.0, 1.0); vec2 way = vAt / max(d, 0.001);
          float ray = fbm(vec3(way * 2.6 + seed, clock * 0.05 - e * 1.6)), fine = fbm(vec3(way * 7.0 - seed, clock * 0.09 - e * 3.0));
          float a = pow(1.0 - e, 4.6) * (0.07 + 0.62 * smoothstep(0.32, 0.78, ray) * (0.45 + fine)) + pow(1.0 - e, 16.0) * 0.6;
          gl_FragColor = vec4(mix(tint, vec3(1.0), 0.45 * pow(1.0 - e, 12.0)) * a * level * level, 1.0);
          #include <colorspace_fragment>
        }`,
    }));
    corona.frustumCulled = false;
    const far = glow(tint, radius * 17, 0.12);
    body.add(corona, far);
    return { body, far };
  }

  const sheet = (size, shade) => {
    const board = document.createElement('canvas'); board.width = board.height = size;
    const pen = board.getContext('2d'), image = pen.createImageData(size, size);
    for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
      const k = (y * size + x) * 4, value = Math.max(0, Math.min(255, shade((x + 0.5) / size * 2 - 1, (y + 0.5) / size * 2 - 1) * 255));
      image.data[k] = image.data[k + 1] = image.data[k + 2] = 255; image.data[k + 3] = value;
    }
    pen.putImageData(image, 0, 0);
    return new THREE.CanvasTexture(board);
  };
  const soft = sheet(128, (x, y) => Math.max(0, 1 - Math.hypot(x, y)) ** 2.6);
  const clouds = [11, 29, 53].map((seed) => {
    const random = dice(seed * 7919), grid = Array.from({ length: 4096 }, random), at = (x, y) => grid[((y & 63) << 6) + (x & 63)];
    const noise = (x, y) => { const i = Math.floor(x), j = Math.floor(y), u = (x - i) ** 2 * (3 - 2 * (x - i)), w = (y - j) ** 2 * (3 - 2 * (y - j)); return (at(i, j) * (1 - u) + at(i + 1, j) * u) * (1 - w) + (at(i, j + 1) * (1 - u) + at(i + 1, j + 1) * u) * w; };
    const fbm = (x, y) => { let sum = 0, part = 0.5; for (let o = 0; o < 5; o++) { sum += noise(x, y) * part; x = x * 2.03 + 5.1; y = y * 2.03 + 1.7; part *= 0.5; } return sum; };
    return sheet(192, (x, y) => { const warp = fbm(x * 2 + 9, y * 2 + 3); return Math.max(0, 1 - Math.hypot(x, y)) ** 1.3 * Math.max(0, fbm(x * 2.4 + warp * 2.2 + 20, y * 2.4 + warp * 1.7 + 20) - 0.3) * 1.9; });
  });
  const sprite = (map, tint, size, opacity) => { const s = new THREE.Sprite(new THREE.SpriteMaterial({ map, color: tint, opacity, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending })); s.scale.setScalar(size); return s; };
  const glow = (tint, size, opacity) => sprite(soft, tint, size, opacity);
  const cloud = (index, tint, size, opacity, turn) => { const s = sprite(clouds[index % clouds.length], tint, size, opacity); s.material.rotation = turn; s.userData.opacity = opacity; return s; };
  const halo = (tint) => new THREE.Mesh(new THREE.RingGeometry(0.94, 1, 72), new THREE.MeshBasicMaterial({ color: tint, side: THREE.DoubleSide, transparent: true, depthTest: false }));

  // Links -------------------------------------------------------------------------
  /** Curved links as screen-space ribbons, so their width is in pixels at any zoom. */
  function ribbons(count, comet) {
    const cuts = comet ? 40 : 26, shape = new THREE.BufferGeometry(), per = (cuts + 1) * 2, total = Math.max(1, count) * per, index = [], step = new Float32Array(total * 2);
    for (let n = 0; n < Math.max(1, count); n++) for (let s = 0; s <= cuts; s++) {
      const k = n * per + s * 2;
      step.set([s / cuts, -1, s / cuts, 1], k * 2);
      if (s < cuts) index.push(k, k + 1, k + 2, k + 1, k + 3, k + 2);
    }
    shape.setIndex(index); shape.setAttribute('aStep', new THREE.BufferAttribute(step, 2)); shape.setAttribute('position', new THREE.BufferAttribute(new Float32Array(total * 3), 3));
    for (const [name, size] of [['aFrom', 3], ['aTo', 3], ['aInk', 4], ['aWide', 1]]) shape.setAttribute(name, new THREE.BufferAttribute(new Float32Array(total * size), size));
    const mesh = new THREE.Mesh(shape, new THREE.ShaderMaterial({
      uniforms: { ...shared, head: { value: 1 } }, transparent: true, depthWrite: false, depthTest: !comet, side: THREE.DoubleSide, blending: comet ? THREE.AdditiveBlending : THREE.NormalBlending,
      vertexShader: `
        attribute vec3 aFrom, aTo; attribute vec2 aStep; attribute vec4 aInk; attribute float aWide;
        uniform vec2 view; uniform float head; varying vec4 vInk; varying float vSide, vEdge, vAlong, vFlow;
        vec3 bend(float t) { vec3 m = (aFrom + aTo) * 0.5; m.y += distance(aFrom, aTo) * 0.2; return mix(mix(aFrom, m, t), mix(m, aTo, t), t); }
        void main() {
          vec4 p = projectionMatrix * viewMatrix * vec4(bend(aStep.x), 1.0), q = projectionMatrix * viewMatrix * vec4(bend(aStep.x + 0.01), 1.0);
          vec2 d = normalize((q.xy / q.w - p.xy / p.w) * view + 1e-5);
          float wide = aWide ${comet ? '* smoothstep(head - 0.5, head, aStep.x)' : ''} + 1.4;
          p.xy += vec2(-d.y, d.x) * aStep.y * wide / view * p.w;
          gl_Position = p; vInk = aInk; vSide = aStep.y; vEdge = 1.0 - 1.4 / wide; vAlong = aStep.x; vFlow = step(1.2, aWide);
        }`,
      fragmentShader: `
        uniform float head, clock; varying vec4 vInk; varying float vSide, vEdge, vAlong, vFlow;
        void main() {
          float alpha = vInk.a * (1.0 - smoothstep(vEdge * 0.6, 1.0, abs(vSide)));
          ${comet ? 'alpha *= pow(smoothstep(head - 0.5, head, vAlong), 1.6) * step(vAlong, head);'
    : `// The links of the chosen note carry small lights, so the eye can follow each one to its end.
          float light = pow(0.5 + 0.5 * cos((vAlong * 2.0 - clock * 0.22) * 6.2832), 22.0);
          alpha *= mix(1.0, 0.5 + 0.5 * light, vFlow) * (0.35 + 0.65 * smoothstep(0.0, 0.12, vAlong) * smoothstep(1.0, 0.88, vAlong));`}
          gl_FragColor = vec4(vInk.rgb, alpha);
          #include <colorspace_fragment>
        }`,
    }));
    mesh.frustumCulled = false; mesh.renderOrder = comet ? 3 : 1;
    const at = shape.attributes;
    return Object.assign(mesh, {
      ends(n, from, to) { const f = at.aFrom.array, t = at.aTo.array; for (let k = n * per; k < (n + 1) * per; k++) { f[k * 3] = from.x; f[k * 3 + 1] = from.y; f[k * 3 + 2] = from.z; t[k * 3] = to.x; t[k * 3 + 1] = to.y; t[k * 3 + 2] = to.z; } },
      ink(n, tint, alpha, wide) { const i = at.aInk.array, w = at.aWide.array; for (let k = n * per; k < (n + 1) * per; k++) { i[k * 4] = tint.r; i[k * 4 + 1] = tint.g; i[k * 4 + 2] = tint.b; i[k * 4 + 3] = alpha; w[k] = wide; } },
      moved() { at.aFrom.needsUpdate = at.aTo.needsUpdate = true; },
      inked() { at.aInk.needsUpdate = at.aWide.needsUpdate = true; },
    });
  }
  function specks(place, tint, size) {
    const shape = new THREE.BufferGeometry();
    shape.setAttribute('position', new THREE.Float32BufferAttribute(place, 3)); shape.setAttribute('tint', new THREE.Float32BufferAttribute(tint, 3)); shape.setAttribute('size', new THREE.Float32BufferAttribute(size, 1));
    const points = new THREE.Points(shape, new THREE.ShaderMaterial({
      uniforms: { ...shared, level: { value: 1 } }, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      vertexShader: 'attribute vec3 tint; attribute float size; uniform float ratio; varying vec3 vTint; void main() { vTint = tint; gl_PointSize = size * ratio; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
      fragmentShader: 'uniform float level; varying vec3 vTint; void main() { float d = length(gl_PointCoord - 0.5) * 2.0; gl_FragColor = vec4(vTint * level * (1.0 - smoothstep(0.2, 1.0, d)), 1.0);\n#include <colorspace_fragment>\n}',
    }));
    points.frustumCulled = false;
    return points;
  }

  /** The far haze is computed once into a cube texture; afterwards it costs nothing. */
  function backdrop() {
    const target = new THREE.WebGLCubeRenderTarget(512, { type: THREE.HalfFloatType }), room = new THREE.Scene();
    room.add(new THREE.Mesh(new THREE.SphereGeometry(10, 48, 32), new THREE.ShaderMaterial({
      side: THREE.BackSide, uniforms: shared,
      vertexShader: 'varying vec3 vWay; void main() { vWay = position; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
      fragmentShader: `${NOISE}
        uniform vec3 space; varying vec3 vWay;
        void main() {
          vec3 w = normalize(vWay); float off = dot(w, normalize(vec3(0.42, 0.82, -0.3))), band = exp(-off * off * 9.0);
          float gas = fbm(w * 2.6 + 1.6 * fbm(w * 2.0)), lane = smoothstep(0.42, 0.62, fbm(w * 5.0 + 4.0));
          vec3 c = space + (vec3(0.0011, 0.0023, 0.0062) * smoothstep(0.3, 0.75, gas) + vec3(0.0052, 0.0034, 0.0036) * band * gas * (1.0 - 0.6 * lane));
          gl_FragColor = vec4(c + (fract(sin(dot(w, vec3(127.1, 311.7, 74.7))) * 43758.5) - 0.5) * 0.0005, 1.0);
        }`,
    })));
    new THREE.CubeCamera(0.1, 50, target).update(renderer, room);
    room.children[0].geometry.dispose(); room.children[0].material.dispose();
    return target.texture;
  }
  return { shared, bodies, air, hoops, star, glow, cloud, halo, ribbons, specks, backdrop };
}
