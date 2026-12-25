// The 3D network as a galaxy. A star is a collection, a planet on one of its orbits is a note (the more links, the
// closer to the star), a ringed planet is among the most linked notes, the moons of a planet are the note's headings, a line
// is a link. Dust, nebulae and far stars are only backdrop. Planets keep their place while a note is open, and the
// whole movement can be switched off.
import * as THREE from './three/three.module.min.js';
import { OrbitControls } from './three/addons/controls/OrbitControls.js';
import { createGfx, dice } from './gok.js';
import { el } from './metin.js';

const V = THREE.Vector3, TAU = Math.PI * 2, FOV = 28, MOONS = 10, RINGED = 3;
const SUNS = ['#ffd9a6', '#cfdfff', '#ffc096', '#f3f3ff', '#ffb097', '#bcd3ff', '#ffeccf', '#ffd0b8'];
const LAND = ['#9fb3c8', '#cdb99b', '#bd8c6c', '#a3b9ae', '#8d9bb8', '#d6cbbd', '#86a7a6', '#b9a19c'];
const INKS = ['space', 'text', 'muted', 'dim', 'focus', 'read', 'write'];
const EVENT = { read: ['read', 'Okundu'], write: ['write', 'Yazıldı'] };
const UP = new V(0, 1, 0), HOME = new V(0.12, 0.8, 1).normalize();
const calm = matchMedia('(prefers-reduced-motion: reduce)');
const cut = (text, size) => (text.length > size ? `${text.slice(0, size - 1).trimEnd()}…` : text);
const hash = (text) => { let h = 2166136261; for (const ch of text) h = Math.imul(h ^ ch.codePointAt(0), 16777619); h ^= h >>> 13; h = Math.imul(h, 0x5bd1e995); return ((h ^ (h >>> 15)) >>> 0) / 4294967296; };

/** Throws when the browser has no WebGL. */
export function createScene(box, canvas, layer, { onSelect, onFolder, describe }) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
  const scene = new THREE.Scene(), camera = new THREE.PerspectiveCamera(FOV, 1, 1, 6000);
  const controls = new OrbitControls(camera, canvas);
  Object.assign(controls, { minDistance: 12, maxDistance: 1200, screenSpacePanning: true, enableDamping: true, dampingFactor: 0.09, rotateSpeed: 0.7 });

  const ink = {}, color = new THREE.Color(), matrix = new THREE.Matrix4(), a = new V(), b = new V(), c = new V();
  let width = 1, height = 1, items = new Map(), systems = [], arcs = [], state = { selected: null, folder: null, matches: null };
  let planets, moons, airs, bands, links, opened = false, follow = false, tracked = null, picked = null, hovered = null, flight = null, manual = false, queued = false, waiting = 0, stale = true;
  let moving = !calm.matches, time = 0, before = 0;
  const live = new Map(); // id -> {kind, start, span, mark}
  const world = new THREE.Group(), sky = new THREE.Group();
  scene.add(sky, world);

  const need = () => { if (!queued) { queued = true; requestAnimationFrame(frame); } };
  const repaint = () => { stale = true; need(); };
  const resting = () => calm.matches || !moving;
  const retired = []; // the old world is freed after the new one is drawn, so compiled shaders are reused
  const dispose = (group) => { group.traverse((o) => { o.geometry?.dispose(); o.material?.dispose(); if (o.isInstancedMesh) o.dispose(); }); group.clear(); };

  const { shared, bodies, air, hoops, star, glow, cloud, halo, ribbons, specks, backdrop } = createGfx(renderer);
  const card = el('div', 'kart');
  card.hidden = true; card.setAttribute('aria-hidden', 'true'); box.append(card);

  // The far sky never changes.
  {
    const random = dice(77), place = [], tint = [], size = [];
    for (let i = 0; i < 2600; i++) {
      const y = random() * 2 - 1, t = random() * TAU, flat = Math.sqrt(1 - y * y), power = 0.05 + 0.75 * random() ** 9;
      color.set(random() > 0.5 ? '#ffe9d2' : '#d5e2ff').multiplyScalar(power);
      place.push(Math.cos(t) * flat * 3000, y * 3000, Math.sin(t) * flat * 3000); tint.push(color.r, color.g, color.b); size.push(1 + power * 1.8);
    }
    sky.add(specks(place, tint, size));
  }

  // Layout: the largest collection in the middle, the others outwards along the two arms of the spiral ------------
  const turn = (radius, arm) => arm * Math.PI + 1.75 * Math.log(radius / 14);
  let stretch = 1; // a wide window gets a wider galaxy
  let dust = null, core = null, gas = [];
  function setData(notes, pairs, shortName) {
    while (retired.length) dispose(retired.pop()); // a hidden page draws nothing, so an older world may still wait here
    retired.push(...world.children); world.clear(); layer.replaceChildren();
    const ranked = notes.map((n) => n.links.length).sort((p, q) => q - p), most = Math.max(RINGED, ranked[Math.floor(ranked.length * 0.1)] ?? 0);
    const groups = new Map();
    for (const note of notes) groups.set(note.folder, [...(groups.get(note.folder) ?? []), note]);
    items = new Map(); hovered = null; picked = null; card.hidden = true;
    systems = [...groups].map(([name, list]) => {
      const size = 1.9 + Math.min(1.9, 0.34 * Math.sqrt(list.length)), orbits = [];
      list.sort((p, q) => q.links.length - p.links.length || p.title.localeCompare(q.title, 'tr'));
      for (let at = 0, room = 3; at < list.length; room += 3) { orbits.push({ r: size + 5 + orbits.length * 5.2, notes: list.slice(at, at + room) }); at += room; }
      return { name, list, size, orbits, r: orbits.at(-1).r + 3.4 };
    }).sort((p, q) => q.list.length - p.list.length || p.name.localeCompare(q.name, 'tr'));
    stretch = camera.aspect > 1 ? 1.45 : 0.9;
    const right = new V().crossVectors(UP, HOME).normalize(), above = new V().crossVectors(HOME, right);
    const span = [0, 0, 0, 0]; // what the opening view already has to hold: left, right, bottom, top
    const hold = (at, r) => [Math.min(span[0], at.dot(right) - r), Math.max(span[1], at.dot(right) + r), Math.min(span[2], at.dot(above) - r * 0.8), Math.max(span[3], at.dot(above) + r * 0.8)];
    systems.forEach((system, index) => {
      const lift = (hash(`${system.name}y`) - 0.5) * 26;
      system.at = new V();
      // Of all free places on the two arms, take the one that keeps the opening view most compact.
      for (let k = 0, least = Infinity; index && (k < 1200 || least === Infinity); k++) {
        const radius = 14 + (k >> 1), angle = turn(radius, k & 1), at = new V(Math.cos(angle) * radius * stretch, lift, Math.sin(angle) * radius / stretch);
        const next = hold(at, system.r), cost = Math.max((next[1] - next[0]) / camera.aspect, next[3] - next[2]) + radius * 0.05;
        if (cost >= least) continue;
        // Apart in space, and apart in the opening view, where a tilted system looks about 0.8 as high as it is wide.
        const free = systems.slice(0, index).every((o) => {
          const reach = o.r + system.r + 2, gap = a.subVectors(at, o.at);
          return Math.hypot(gap.x, gap.z) > reach && Math.hypot(gap.dot(right) / reach, gap.dot(above) / (reach * 0.8)) > 1;
        });
        if (free) { least = cost; system.at = at; }
      }
      span.splice(0, 4, ...hold(system.at, system.r));
      const lean = new THREE.Quaternion().setFromEuler(new THREE.Euler((hash(`${system.name}a`) - 0.5) * 0.75, 0, (hash(`${system.name}b`) - 0.5) * 0.75));
      system.u = new V(1, 0, 0).applyQuaternion(lean); system.w = new V(0, 0, 1).applyQuaternion(lean);
      system.tint = SUNS[index % SUNS.length];
      Object.assign(system, star(system.tint, system.size));
      system.body.position.copy(system.at);
      world.add(system.body);
      system.label = tag('koleksiyon', shortName(system.name));
      system.orbits.forEach((orbit, k) => {
        const line = new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(Array.from({ length: 128 }, (_, i) => ring(system, orbit.r, i * TAU / 128, new V()))), new THREE.LineBasicMaterial({ color: '#8e9ab0', transparent: true, depthWrite: false }));
        orbit.line = line; world.add(line);
        const start = hash(`${system.name}${k}`) * TAU;
        orbit.notes.forEach((note, i) => {
          const r = 1.15 + Math.min(1.25, 0.42 * Math.sqrt(note.links.length)), shown = note.headings.slice(0, MOONS), ringed = note.links.length >= most;
          const item = { note, system, orbit, r, ringed, seed: hash(note.id), angle: start + i * TAU / orbit.notes.length, speed: 1.5 / orbit.r ** 1.5, top: new V(), label: tag('', cut(note.title, 34)) };
          if (ringed) item.tilt = new THREE.Quaternion().setFromEuler(new THREE.Euler(-Math.PI / 2 + (item.seed - 0.5) * 0.9, (hash(`${note.id}t`) - 0.5) * 0.9, 0));
          item.beads = shown.map((heading, n) => ({ heading, n, at: new V(), item }));
          items.set(note.id, item);
        });
      });
    });
    for (const holder of [...systems, ...items.values()]) measure(holder.label);
    for (const id of live.keys()) badge(id);

    const all = [...items.values()];
    planets = bodies(all.length, 48, false); moons = bodies(all.reduce((sum, i) => sum + i.beads.length, 0), 16, true);
    airs = air(planets); bands = hoops(all.filter((i) => i.ringed).length);
    world.add(planets, moons, airs, bands);
    let m = 0, h = 0;
    const dress = (mesh, index, tone, item, seed) => { const g = mesh.geometry.attributes; color.set(tone); g.tone.setXYZ(index, color.r, color.g, color.b); g.sun.setXYZ(index, item.system.at.x, item.system.at.y, item.system.at.z); g.look.setXYZ(index, seed, 1, 0); };
    all.forEach((item, i) => {
      dress(planets, i, LAND[Math.floor(item.seed * LAND.length)], item, item.seed);
      if (item.ringed) dress(bands, h++, LAND[Math.floor(item.seed * LAND.length)], item, item.seed);
      for (const bead of item.beads) dress(moons, m++, '#c3c8d2', item, item.seed + bead.n * 0.13);
    });
    arcs = pairs.map(([p, q]) => ({ from: items.get(p.id), to: items.get(q.id) }));
    links = ribbons(arcs.length, false); links.visible = arcs.length > 0;
    world.add(links);
    buildDust();
    picked = halo(ink.focus ?? '#ffffff'); picked.visible = false; picked.renderOrder = 2; world.add(picked);
    move(); repaint();
    if (!manual) aim(false);
    if (opened || calm.matches || !items.size) return;
    // One entrance, on the first visit of the page: the camera comes in from outside the galaxy.
    opened = true;
    const goal = { position: camera.position.clone(), target: controls.target.clone() };
    camera.position.sub(goal.target).multiplyScalar(2.2).applyAxisAngle(UP, -0.9).add(goal.target);
    flight = { start: performance.now(), span: 2300, position: camera.position.clone(), target: goal.target.clone(), goal };
  }
  function ring(system, radius, angle, out) { return out.copy(system.at).addScaledVector(system.u, Math.cos(angle) * radius).addScaledVector(system.w, Math.sin(angle) * radius); }
  function buildDust() {
    const reach = Math.max(40, ...systems.map((s) => Math.hypot(s.at.x / stretch, s.at.z * stretch) + s.r)) * 1.2, random = dice(4242), place = [], tint = [], size = [];
    const bell = () => (random() + random() + random() - 1.5) / 1.5;
    for (let i = 0; i < 15000; i++) {
      const radius = 6 + reach * random() ** 0.85, spread = (5 + radius * 0.17) * bell(), angle = turn(radius, i % 2) + spread / radius * 1.6;
      const fade = Math.max(0, 1 - radius / (reach * 1.08)), power = (0.02 + 0.22 * random() ** 9) * (0.35 + fade);
      color.set('#ffdcb4').lerp(a2.set('#a9c4ff'), Math.min(1, radius / reach * 1.3)).multiplyScalar(power);
      place.push(Math.cos(angle) * (radius + spread * 0.4) * stretch, bell() * (2.5 + 7 * fade * fade), Math.sin(angle) * (radius + spread * 0.4) / stretch);
      tint.push(color.r, color.g, color.b); size.push(1 + random() * 1.2);
    }
    dust = specks(place, tint, size);
    core = glow('#ffd8ae', reach * 1.5, 0.06);
    world.add(dust, core);
    // Gas along the arms: warm near the middle, blue further out.
    gas = Array.from({ length: 30 }, (_, i) => {
      const radius = reach * (0.12 + 0.85 * (i + random()) / 30), angle = turn(radius, i % 2) + (random() - 0.5) * 0.5, far = radius / reach;
      const tone = far < 0.35 ? ['#e0924f', '#cc6f62'][i % 2] : ['#3f6fe0', '#5f8ff0', '#2f93b0', '#7d62c8'][i % 4];
      const puff = cloud(i, tone, reach * (0.3 + 0.32 * random()), 0.07 + 0.08 * random(), random() * TAU);
      puff.position.set(Math.cos(angle) * radius * stretch, (random() - 0.5) * 10 - 6, Math.sin(angle) * radius / stretch);
      return puff;
    });
    world.add(...gas);
  }
  const a2 = new THREE.Color();

  /** Put every planet, moon and link where it is at the current time. */
  function move() {
    let i = 0, m = 0, h = 0;
    for (const item of items.values()) {
      ring(item.system, item.orbit.r, item.angle + time * item.speed, item.top);
      planets.setMatrixAt(i++, matrix.makeScale(item.r, item.r, item.r).setPosition(item.top));
      if (item.ringed) bands.setMatrixAt(h++, matrix.compose(item.top, item.tilt, a.setScalar(item.r)));
      const away = item.r * (item.ringed ? 2.5 : 1.6) + 1;
      item.beads.forEach((bead, n) => {
        const angle = item.seed * TAU + n * TAU / item.beads.length + time * 0.12;
        bead.at.copy(item.top).addScaledVector(item.system.u, Math.cos(angle) * away).addScaledVector(item.system.w, Math.sin(angle) * away);
        moons.setMatrixAt(m++, matrix.makeScale(0.3, 0.3, 0.3).setPosition(bead.at));
      });
    }
    arcs.forEach((link, n) => links.ends(n, link.from.top, link.to.top));
    planets.instanceMatrix.needsUpdate = moons.instanceMatrix.needsUpdate = bands.instanceMatrix.needsUpdate = true;
    links.moved();
  }

  function tag(cls, text) {
    const node = el('span', `etiket ${cls}`), badge = el('b', 'rozet');
    badge.hidden = true;
    node.append(el('span', '', text), badge);
    layer.append(node);
    return { node, badge, w: 0, h: 0, spot: 0, on: false };
  }
  function measure(label) { label.w = label.node.offsetWidth; label.h = label.node.offsetHeight; }

  // What is in focus --------------------------------------------------------
  const chosen = () => items.get(state.selected);
  const near = (one, item) => item === one || one.note.links.some((n) => n.id === item.note.id);
  function lit(item) {
    if (live.has(item.note.id)) return true;
    if (chosen()) return near(chosen(), item);
    if (state.matches) return state.matches.has(item.note.id);
    return state.folder === null || item.note.folder === state.folder;
  }
  function paint(now) {
    const one = chosen(), power = (item) => { const e = live.get(item.note.id); return e ? Math.max(0, Math.min(1, (e.start + e.span - now) / (e.span * 0.3))) : 0; };
    const tintOf = (item) => ink[EVENT[live.get(item.note.id).kind][0]];
    const quiet = Math.max(0.16, 0.46 * Math.min(1, Math.sqrt(30 / Math.max(1, arcs.length)))); // more links, fainter lines
    let i = 0, m = 0, h = 0;
    for (const system of systems) system.level = one || state.matches ? 0.35 : state.folder !== null && state.folder !== system.name ? 0.25 : 1;
    for (const item of items.values()) {
      const level = lit(item) ? 1 : 0.2, heat = power(item);
      if (level === 1) item.system.level = Math.max(item.system.level, 0.8);
      const wear = (mesh, index) => { const g = mesh.geometry.attributes; if (heat) { const t = tintOf(item); g.heat.setXYZ(index, t.r, t.g, t.b); } g.look.setY(index, level); g.look.setZ(index, heat * 0.85); };
      wear(planets, i++); if (item.ringed) wear(bands, h++);
      for (let n = 0; n < item.beads.length; n++) wear(moons, m++);
    }
    arcs.forEach(({ from, to }, n) => {
      const heat = Math.max(power(from), power(to)), mine = [one, hovered].some((x) => x && (x === from || x === to));
      const base = mine ? 0.95 : lit(from) && lit(to) ? quiet : 0.05;
      color.copy(mine ? ink.text : ink.muted); if (heat) color.lerp(tintOf(power(from) >= power(to) ? from : to), heat);
      links.ink(n, color, base + (0.95 - base) * heat, mine || heat > 0.2 ? 1.8 : 0.7);
    });
    for (const system of systems) {
      const s = system.level;
      system.body.material.uniforms.level.value = s; system.far.material.opacity = 0.12 * s * s;
      for (const orbit of system.orbits) orbit.line.material.opacity = one && one.orbit === orbit ? 0.6 : 0.2 * s;
    }
    const calmSky = one || state.matches || state.folder !== null ? 0.45 : 1;
    dust.material.uniforms.level.value = calmSky; core.material.opacity = 0.06 * calmSky;
    for (const puff of gas) puff.material.opacity = puff.userData.opacity * calmSky;
    for (const mesh of [planets, moons, bands]) mesh.geometry.attributes.heat.needsUpdate = mesh.geometry.attributes.look.needsUpdate = true;
    links.inked();
    picked.visible = Boolean(one);
  }

  // Live events: a comet flies into the note that is written, and out of the note that is read ----------------
  function event(kind, id, brief) {
    const item = items.get(id);
    if (!item || !EVENT[kind]) return;
    if (follow && !state.selected) { tracked = id; manual = false; aim(true); }
    forget(id);
    const tint = ink[EVENT[kind][0]], mark = new THREE.Group(), tail = ribbons(1, true);
    tail.ink(0, tint, 1, 5);
    mark.add(tail, glow(tint, 1, 1), glow(tint, 1, 0.5), halo(tint), halo(tint));
    mark.children.forEach((child) => { child.renderOrder = 3; });
    scene.add(mark);
    live.set(id, { kind, start: performance.now(), span: brief ? 2300 : 8000, mark });
    badge(id);
    repaint();
  }
  /** "Okundu" or "Yazıldı" beside the name for as long as the event is on screen. */
  function badge(id) {
    const { kind } = live.get(id), label = items.get(id)?.label;
    if (!label) return;
    label.badge.textContent = EVENT[kind][1]; label.badge.className = `rozet ${kind}`; label.badge.hidden = false;
    measure(label);
  }
  function forget(id) {
    const old = live.get(id);
    if (!old) return;
    dispose(old.mark); scene.remove(old.mark); live.delete(id);
    const label = items.get(id)?.label;
    if (label) { label.badge.hidden = true; measure(label); }
  }
  function stepEvents(now) {
    const size = Math.max(0.7, camera.position.distanceTo(controls.target) / 130);
    for (const [id, e] of [...live]) {
      const item = items.get(id), age = Math.max(0, now - e.start);
      if (!item || age > e.span) { forget(id); continue; }
      const [tail, head, aura, wave, still] = e.mark.children, end = Math.min(1, (e.span - age) / 900), cycle = (age % 2400) / 1500, still1 = resting();
      a.subVectors(item.top, item.system.at).setY(0).normalize().addScaledVector(UP, 1.1).multiplyScalar(24 * size).add(item.top);
      const [from, to] = e.kind === 'write' ? [a, item.top] : [item.top, a], t = still1 ? 1 : Math.min(1.42, cycle ** (e.kind === 'write' ? 1.6 : 0.8) * 1.0);
      tail.ends(0, from, to); tail.moved(); tail.inked(); tail.material.uniforms.head.value = still1 ? 1 : t; tail.visible = still1 || t < 1.4;
      c.addVectors(from, to).multiplyScalar(0.5); c.y += from.distanceTo(to) * 0.2;
      const s = Math.min(1, t); b.lerpVectors(from, c, s).lerp(c.lerp(to, s), s);
      head.position.copy(b); head.scale.setScalar(5 * size); head.material.opacity = t <= 1 ? end : 0;
      aura.position.copy(item.top); aura.scale.setScalar(Math.max(item.r * 7, 9 * size)); aura.material.opacity = 0.55 * end;
      const landed = e.kind === 'write' && !still1 ? Math.max(0, (cycle - 1) * 1.6) : Math.min(1, cycle);
      wave.position.copy(item.top); wave.quaternion.copy(camera.quaternion); wave.scale.setScalar(Math.max(item.r, 1.4 * size) * (1.4 + 3 * landed)); wave.material.opacity = landed > 0 && !still1 ? Math.max(0, 1 - landed) * end : 0;
      still.position.copy(item.top); still.quaternion.copy(camera.quaternion); still.scale.setScalar(Math.max(item.r * 1.5, 1.9 * size)); still.material.opacity = end;
    }
    if (tracked && !live.size) { tracked = null; if (!manual) aim(true); }
  }

  // Camera --------------------------------------------------------------------
  /** The nearest camera that keeps every point inside the frame, seen from the given direction. */
  function frameFor(points, direction, nearest) {
    const f = direction.clone().negate(), right = new V().crossVectors(f, UP).normalize(), u = new V().crossVectors(right, f);
    const tall = Math.tan(THREE.MathUtils.degToRad(FOV / 2)), kv = tall * 0.86, kh = tall * camera.aspect * (width < 520 ? 0.72 : 0.88);
    let r = -Infinity, l = -Infinity, t = -Infinity, d = -Infinity, sum = 0;
    for (const p of points) {
      const x = p.dot(right), y = p.dot(u), z = p.dot(f);
      r = Math.max(r, x - kh * z); l = Math.max(l, -x - kh * z); t = Math.max(t, y - kv * z); d = Math.max(d, -y - kv * z); sum += z;
    }
    const middle = sum / points.length, depth = Math.min(-(r + l) / (2 * kh), -(t + d) / (2 * kv), middle - nearest);
    const position = right.multiplyScalar((r - l) / 2).addScaledVector(u, (t - d) / 2).addScaledVector(f, depth);
    return { position, target: position.clone().addScaledVector(f, middle - depth), distance: middle - depth };
  }
  /** How far the nearest other body stays from the line between the camera and the note. */
  function clearance(eye, one) {
    let least = Infinity;
    const ray = b.subVectors(one.top, eye), length = ray.lengthSq();
    const test = (point, r) => { const t = Math.max(0, Math.min(1, c.subVectors(point, eye).dot(ray) / length)); least = Math.min(least, c.addScaledVector(ray, -t).length() - r - (1 - t) * 6); };
    for (const system of systems) test(system.at, system.size * 1.3);
    for (const item of items.values()) if (item !== one) test(item.top, item.r);
    return least;
  }
  function aim(animate) {
    if (!items.size) return;
    const one = chosen() ?? items.get(tracked), system = one ? null : systems.find((s) => s.name === state.folder);
    const away = new V().subVectors(camera.position, controls.target).normalize(), from = !one && !system || away.lengthSq() < 0.5 ? HOME : away;
    let goal;
    if (one) {
      const group = [one, ...one.note.links.map((n) => items.get(n.id)).filter(Boolean)], points = group.flatMap((i) => [i.top, new V(i.top.x, i.top.y + i.r + 3, i.top.z), new V(i.top.x, i.top.y - i.r - 3, i.top.z)]);
      // Try a circle of directions and keep the one where no star or planet stands before the note.
      let best = -Infinity;
      for (let i = 0; i < 24; i++) {
        const direction = new V(from.x, 0, from.z).normalize().applyAxisAngle(UP, i * TAU / 24).setY(0.55).normalize();
        let view = frameFor(points, direction, 48);
        // With far-away neighbours the note itself matters most: stay close enough to read its headings.
        if (view.distance > 95) view = { target: one.top.clone(), position: one.top.clone().addScaledVector(direction, 62) };
        const score = Math.min(9, clearance(view.position, one)) - Math.min(i, 24 - i) * 0.12;
        if (score > best) { best = score; goal = view; }
      }
    } else goal = frameFor((system ? [system] : systems).flatMap((s) => Array.from({ length: 12 }, (_, i) => ring(s, s.r, i * TAU / 12, new V()))), from, 52);
    controls.maxDistance = Math.max(controls.maxDistance, (goal.distance ?? 0) * 1.1); // a vault with many folders needs a wider view
    if (animate && !resting()) flight = { start: performance.now(), span: flight?.span ?? 1100, position: camera.position.clone(), target: controls.target.clone(), goal };
    else { flight = null; camera.position.copy(goal.position); controls.target.copy(goal.target); controls.update(); }
    need();
  }
  function zoom(factor) {
    flight = null; manual = true;
    camera.position.sub(controls.target).multiplyScalar(factor).clampLength(controls.minDistance, controls.maxDistance).add(controls.target);
    controls.update(); need();
  }

  // Labels: never on top of each other or of a planet. What does not fit is left out. ----
  function screen(point) {
    c.copy(point).applyMatrix4(camera.matrixWorldInverse);
    const depth = -c.z;
    c.applyMatrix4(camera.projectionMatrix);
    return { x: (c.x + 1) / 2 * width, y: (1 - c.y) / 2 * height, depth };
  }
  function placeLabels() {
    const unit = height / (2 * Math.tan(THREE.MathUtils.degToRad(FOV / 2))), one = chosen(), wanted = [];
    // What already stands on the screen, sorted into squares so that a name is compared with its neighbours only.
    const grid = new Map(), squares = ([x, y, r, b], visit) => {
      for (let i = Math.max(0, x) >> 6; i <= Math.min(width, r) >> 6; i++) for (let k = Math.max(0, y) >> 6; k <= Math.min(height, b) >> 6; k++) if (visit(i * 1024 + k)) return true;
      return false;
    };
    const take = (thing) => squares(thing.box, (at) => { if (grid.has(at)) grid.get(at).push(thing); else grid.set(at, [thing]); });
    take({ box: [width - 48, 0, width, 160] });
    const solid = (thing, point, r, soft) => { const p = screen(point), pr = r * unit / p.depth; Object.assign(thing, { p, pr }); if (p.depth > 1) take({ body: true, soft, box: [p.x - pr, p.y - pr, p.x + pr, p.y + pr] }); };
    for (const system of systems) solid(system, system.at, system.size);
    for (const item of items.values()) solid(item, item.top, item === one ? item.r * 1.55 : item.ringed ? item.r * 1.35 : item.r, Boolean(one) && !lit(item));
    const beside = (p, r, w, h) => [[p.x + r + 6, p.y - h / 2], [p.x - r - 6 - w, p.y - h / 2]];
    for (const item of items.values()) {
      const { label, p, pr } = item, on = lit(item);
      let rank = 0;
      if (item === one) rank = 100; else if (item === hovered) rank = 0; else if (live.has(item.note.id)) rank = 90;
      else if (one) rank = on ? 60 : 0; else if (on) rank = 10 + item.note.links.length * 0.3 + (label.on ? 4 : 0);
      if (rank) wanted.push({ label, rank, p, spots: [[p.x - label.w / 2, p.y - pr - 6 - label.h], ...beside(p, pr, label.w, label.h), [p.x - label.w / 2, p.y + pr + 6]], main: item === one || item === hovered });
    }
    if (one) for (const bead of one.beads) {
      bead.label ??= tag('baslik', cut(bead.heading.text, 40));
      if (!bead.label.w) measure(bead.label);
      const p = screen(bead.at), pr = 0.3 * unit / p.depth, { w, h } = bead.label;
      wanted.push({ label: bead.label, rank: bead === hovered ? 96 : 80 - bead.n, p, spots: [...beside(p, pr, w, h), [p.x - w / 2, p.y + pr + 4], [p.x - w / 2, p.y - pr - 4 - h]] });
    }
    for (const system of systems) {
      const { p, pr } = system, { w, h } = system.label, rim = system.r * unit / p.depth, edge = rim * 0.62;
      system.label.node.classList.toggle('sonuk', system.level < 1);
      if (p.x < 0 || p.x > width || p.y < 0 || p.y > height) continue; // a name without its star says nothing
      if (system !== hovered && (!one || one.system === system)) wanted.push({ label: system.label, rank: 50, p, spots: [[p.x - w / 2, p.y + pr + 7], [p.x - w / 2, p.y - pr - 7 - h], ...beside(p, pr, w, h), [p.x - w / 2, p.y + edge], [p.x - w / 2, p.y - edge - h], [p.x + edge * 1.4, p.y - h / 2], [p.x - edge * 1.4 - w, p.y - h / 2], [p.x - w / 2, p.y + rim], [p.x - w / 2, p.y - rim - h]] });
    }
    if (hovered?.p && hovered !== one && !card.hidden) {
      const { p, pr } = hovered, x = p.x + pr + 14 + card.w < width - 8 ? p.x + pr + 14 : p.x - pr - 14 - card.w, y = Math.max(8, Math.min(height - card.h - 8, p.y - card.h / 2));
      card.style.transform = `translate3d(${Math.round(Math.max(8, x))}px, ${Math.round(y)}px, 0)`;
      take({ box: [x - 4, y - 4, x + card.w + 4, y + card.h + 4] });
    }
    wanted.sort((p, q) => q.rank - p.rank);
    const seen = new Set();
    let left = width < 520 ? 12 : 40;
    for (const { label, rank, p, spots, main } of wanted) {
      if (p.depth < 1 || (rank < 50 && !left)) continue;
      const order = [label.spot < 4 ? label.spot : 0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9].filter((n, i, all) => spots[n] && all.indexOf(n) === i);
      // A chosen, hovered or live note always gets its name: if nothing is free, the name may cover other planets.
      for (const [s, force] of [...order.map((n) => [n, false]), ...(rank >= 90 ? order.map((n) => [n, true]) : [])]) {
        const [x, y] = spots[s], frame = [x - 4, y - 1, x + label.w + 4, y + label.h + 1];
        if (frame[0] < 4 || frame[1] < 4 || frame[2] > width - 4 || frame[3] > height - 4) continue;
        const hits = (t) => !(t.soft && rank >= 60) && !(force && t.body) && frame[0] < t.box[2] && frame[2] > t.box[0] && frame[1] < t.box[3] && frame[3] > t.box[1];
        if (squares(frame, (at) => grid.get(at)?.some(hits))) continue;
        take({ box: frame }); seen.add(label); label.spot = s;
        if (rank < 50) left--;
        label.node.style.transform = `translate3d(${x.toFixed(1)}px, ${y.toFixed(1)}px, 0)`;
        label.node.classList.toggle('secili', Boolean(main));
        break;
      }
    }
    for (const holder of [...systems, ...items.values(), ...[...items.values()].flatMap((i) => i.beads)]) {
      const label = holder.label;
      if (!label) continue;
      const on = seen.has(label);
      if (label.on !== on) { label.on = on; label.node.classList.toggle('var', on); }
    }
  }

  function frame(now) {
    queued = false;
    const drifting = moving && items.size > 0, dt = Math.min(0.1, (now - before) / 1000);
    before = now;
    slow = drifting && dt > 0.065 ? slow + 1 : Math.max(0, slow - 1);
    quick = drifting && dt < 0.04 ? quick + 1 : 0;
    if (slow > 40 && sharp > 0.5) { sharp *= 0.8; slow = 0; fit(); }
    // The slow spell is over: give the pixels back, but do not swing between the two for ever.
    if (quick > 300 && sharp < 1 && raises < 6) { sharp = Math.min(1, sharp / 0.8); quick = 0; raises++; fit(); }
    if (drifting) { shared.clock.value += dt; if (!state.selected && planets) { time += dt; move(); } }
    if (flight) {
      const t = Math.min(1, Math.max(0, now - flight.start) / flight.span), e = t < 0.5 ? 4 * t ** 3 : 1 - (2 - 2 * t) ** 3 / 2;
      camera.position.lerpVectors(flight.position, flight.goal.position, e);
      controls.target.lerpVectors(flight.target, flight.goal.target, e);
      if (t >= 1) flight = null;
    }
    controls.update();
    camera.updateMatrixWorld();
    sky.position.copy(camera.position);
    const busy = live.size > 0;
    if (busy) stepEvents(now);
    if (planets && (busy || stale)) { paint(now); stale = false; }
    const one = chosen();
    if (one) { picked.position.copy(one.top); picked.quaternion.copy(camera.quaternion); picked.scale.setScalar(one.r * 1.45); }
    renderer.render(scene, camera);
    while (retired.length) dispose(retired.pop());
    placeLabels();
    if (mouse) hover(pick(mouse));
    if (flight || (live.size && !resting())) need();
    else if ((drifting || live.size) && !waiting) waiting = setTimeout(() => { waiting = 0; need(); }, drifting ? 24 : 400); // the slow drift needs no more than about 30 frames a second
  }

  // Pointer ---------------------------------------------------------------------
  let mouse = null; // planets move on under a resting pointer, so what it points at is looked up every frame
  const spot = (e) => { const rect = canvas.getBoundingClientRect(); return [e.clientX - rect.left, e.clientY - rect.top]; };
  function pick([x, y]) {
    let best = null, least = 1;
    const test = (thing, p, reach) => { const d = Math.hypot(p.x - x, p.y - y) / reach; if (p.depth > 0 && d < least) { best = thing; least = d; } };
    for (const system of systems) if (system.p) test(system, system.p, Math.max(12, system.pr));
    for (const item of items.values()) if (item.p) test(item, item.p, Math.max(14, item.pr + 6));
    if (chosen()) for (const bead of chosen().beads) test(bead, screen(bead.at), 10);
    return best;
  }
  function hover(next) {
    if (next === hovered) return;
    hovered = next; canvas.classList.toggle('ustunde', Boolean(next));
    card.hidden = !next || Boolean(next.heading) || next === chosen();
    if (!card.hidden) { card.replaceChildren(...describe(next.note ?? null, next.name)); card.w = card.offsetWidth; card.h = card.offsetHeight; }
    repaint();
  }
  let down = null;
  canvas.addEventListener('pointermove', (e) => { mouse = e.buttons || e.pointerType === 'touch' ? null : spot(e); if (mouse) hover(pick(mouse)); });
  canvas.addEventListener('pointerleave', () => { mouse = null; hover(null); });
  canvas.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; });
  canvas.addEventListener('pointerup', (e) => {
    if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 5) return;
    const hit = pick(spot(e));
    if (hit?.note) onSelect(hit.note.id); else if (hit?.heading) onSelect(state.selected, hit.n); else if (hit) onFolder(hit.name);
  });
  controls.addEventListener('start', () => { flight = null; manual = true; });
  controls.addEventListener('change', need);

  let sharp = 1, slow = 0, quick = 0, raises = 0; // a slow graphics card gets fewer pixels instead of a stuttering picture
  function fit() {
    width = Math.max(1, box.clientWidth); height = Math.max(1, box.clientHeight);
    shared.view.value.set(width, height); shared.ratio.value = Math.min(devicePixelRatio, 2) * sharp;
    renderer.setPixelRatio(shared.ratio.value); renderer.setSize(width, height, false);
    camera.aspect = width / height; camera.updateProjectionMatrix();
  }
  const style = getComputedStyle(box);
  for (const name of INKS) ink[name] = new THREE.Color(style.getPropertyValue(`--${name}`).trim());
  shared.space.value = ink.space;
  scene.background = backdrop();
  canvas.addEventListener('webglcontextrestored', () => { scene.background = backdrop(); repaint(); });
  fit();
  new ResizeObserver(() => { fit(); if (!manual) aim(Boolean(flight)); need(); }).observe(box);

  return {
    setData, event, zoom,
    get moving() { return moving; },
    setMotion(on) { moving = on; if (!on && flight) flight.start = -Infinity; repaint(); }, // a camera on its way arrives at once
    setFollow(on) { follow = on; if (!on && tracked) { tracked = null; if (!manual) aim(true); } },
    tint: (name) => systems.find((s) => s.name === name)?.tint,
    clearEvents() { if (tracked) { tracked = null; if (!manual) aim(true); } for (const id of [...live.keys()]) forget(id); repaint(); },
    setFocus(next) {
      const moved = next.selected !== state.selected || next.folder !== state.folder;
      state = next;
      if (moved) { manual = false; aim(true); }
      repaint();
    },
    home() { manual = false; aim(true); },
  };
}
