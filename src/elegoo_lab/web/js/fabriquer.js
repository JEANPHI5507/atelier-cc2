import * as THREE from 'three';
import { OrbitControls } from '../vendor/addons/OrbitControls.js';
import { GLTFLoader } from '../vendor/addons/GLTFLoader.js';
import { $, api, ctx, dur, durSec, esc, fmtG, nice, sizeTxt, toast } from './core.js';
import { panelEdit, panelTry, poseEdit, poseTry, leaveMode, stale } from './essayer.js';
import { analysis, bindSend, colourName, files, info, mapString, mapping, needs, palString, rotatedSize, sel, trays, turned, xform } from './lab.js';

/* « Fabriquer »: a model from the spools to the finished object. The part in 3D plays each step (it rises layer by
   layer while it prints, then its pieces come together), and the list below says what to do, with the real actions. */
export let v = null, fab = null;
export let mode = 'fab';
let seq = 0, at = 0, playing = false, last = 0, isolated = -1;
export const isMode = m => mode === m;
const calm = matchMedia('(prefers-reduced-motion: reduce)'), PLAY = 2600;   // ms per step
const svg = id => `<svg class="i"><use href="#i-${id}"/></svg>`;
const ease = t => t * t * (3 - 2 * t), clamp = (x, a = 0, b = 1) => Math.max(a, Math.min(b, x));

function viewer() {
  const host = $('fab-3d'), r = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
  r.setPixelRatio(Math.min(devicePixelRatio || 1, 2)); r.localClippingEnabled = true; r.shadowMap.enabled = true; host.append(r.domElement);
  const sc = new THREE.Scene(), cam = new THREE.PerspectiveCamera(32, 1, 1, 9000); cam.up.set(0, 0, 1);
  const hemi = new THREE.HemisphereLight(0xffffff, 0x4a4a52, 1.9); sc.add(hemi);
  const sun = new THREE.DirectionalLight(0xffffff, 2.1); sun.castShadow = true; sun.shadow.mapSize.set(1024, 1024); sun.shadow.bias = -.0015; sc.add(sun, sun.target);
  const ctl = new OrbitControls(cam, r.domElement); ctl.enableDamping = true; ctl.enablePan = false; ctl.autoRotateSpeed = 1.1;
  ctl.addEventListener('start', () => { ctl.autoRotate = false; });
  const fit = () => { const w = host.clientWidth, h = host.clientHeight; if (w && h) { r.setSize(w, h, false); cam.aspect = w / h; cam.updateProjectionMatrix(); } };
  new ResizeObserver(fit).observe(host);
  r.setAnimationLoop(now => {
    if (!$('fab').open) { last = 0; return; }
    if (playing && fab && mode === 'fab') {
      at = Math.min(Math.floor(at + 1e-6) + 1 - 1e-4, at + (last ? now - last : 0) / PLAY);
      if (at % 1 > .9998) { playing = false; at = Math.floor(at) + .9999; }
      pose();
    }
    last = now; ctl.update(); r.render(sc, cam);
  });
  return { r, sc, cam, ctl, sun, hemi, fit, clip: new THREE.Plane(new THREE.Vector3(0, 0, -1), 1e6), root: null };
}

/* ---- the pieces ---- */
const cutQuery = () => `${+$('height').value ? 'height=' + +$('height').value + '&' : ''}map=${encodeURIComponent(mapString())}&pal=${encodeURIComponent(palString())}`;
async function load(f) {
  const url = `/lab/api/models/${encodeURIComponent(f.name)}`, tall = +$('height').value, z = info?.size_mm?.[2];
  // as it will be sliced: quarter turns first, then each axis of the plate, then the final height
  const s3 = xform().length > 3 ? xform().slice(3, 6) : [1, 1, 1], full = info?.size_mm && rotatedSize(info.size_mm), k = !tall || !z ? 1 : tall / full[2], big = full && !info.unitless && Math.max(...full) * k > 256;
  let ranges, plan = null, glb;
  if (big) {
    plan = await api(`/models/${encodeURIComponent(f.name)}/cut-plan?${cutQuery()}`);
    glb = `${url}/cut-preview.glb?${cutQuery()}`; ranges = plan.pieces;
  } else {
    ranges = await api(`/models/${encodeURIComponent(f.name)}/pieces`).catch(() => []);
    glb = `${url}/preview.glb?map=${encodeURIComponent(mapString())}&pal=${encodeURIComponent(palString())}&v=${Math.round(f.mtime)}`;
  }
  const g = await new GLTFLoader().loadAsync(glb), meshes = [];
  g.scene.updateMatrixWorld(true); g.scene.traverse(o => { if (o.isMesh) meshes.push(o); });
  const geos = meshes.map(m => { const q = m.geometry.index ? m.geometry.toNonIndexed() : m.geometry.clone(); q.applyMatrix4(m.matrixWorld); return q; });
  const all = geos[0]; if (!all) throw new Error('modèle vide');
  const exact = geos.length === 1 && ranges.length > 1 && ranges.every(r => r.count);
  const S = plan ? [1, 1, 1] : s3.map(x => x * k), flip = S[0] < 0,
    M = new THREE.Matrix4().makeRotationFromEuler(new THREE.Euler(...(plan ? [0, 0, 0] : turned).map(THREE.MathUtils.degToRad), 'ZYX')).premultiply(new THREE.Matrix4().makeScale(...S)), P = new THREE.Vector3(), list = exact ? ranges : [{ name: plan ? nice(f.name) : ranges[0]?.name || nice(f.name), first: 0, count: Infinity }];
  const pieces = list.map((r, i) => {
    const src = exact ? [all] : geos, pos = [], col = [];
    for (const q of src) {
      const p = q.attributes.position, c = q.attributes.color, end = Math.min(p.count, exact ? (r.first + r.count) * 3 : p.count), s = r.shift || [0, 0, 0];
      for (let n = exact ? r.first * 3 : 0; n < end; n++) {   // Y up -> the plate's axes, z up
        const q3 = flip && n % 3 ? n - n % 3 + 3 - n % 3 : n;   // mirrored: the other way round, so that faces still look outside
        P.set(p.getX(q3) - s[0], -p.getZ(q3) - s[1], p.getY(q3) - s[2]).applyMatrix4(M); pos.push(P.x, P.y, P.z);
        if (c) col.push(c.getX(q3), c.getY(q3), c.getZ(q3));
      }
    }
    const geo = new THREE.BufferGeometry(); geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    if (col.length === pos.length) geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
    geo.computeVertexNormals(); geo.computeBoundingBox();
    const box = geo.boundingBox, size = box.getSize(new THREE.Vector3());
    return { file: r.name, name: plan && exact ? `Pièce ${i + 1}` : nice(r.name || `Pièce ${i + 1}`), geo, box, size: plan && r.size_mm || size.toArray(), out: new THREE.Vector3() };
  });
  return { f, plan: exact || !plan ? plan : { ...plan, blind: true }, S, ...finish(pieces) };
}
function finish(pieces) {
  // in place only when the pieces touch one another: a kit laid out on the plate says nothing about how it goes together
  const near = (a, b) => a.box.clone().expandByScalar(.8).intersectsBox(b.box), seen = new Set([0]), todo = [0];
  while (todo.length) { const a = todo.pop(); pieces.forEach((p, i) => { if (!seen.has(i) && near(pieces[a], p)) { seen.add(i); todo.push(i); } }); }
  return { pieces, joined: pieces.length > 1 && seen.size === pieces.length, order: pieces.map((_, i) => i).sort((a, b) => pieces[a].box.min.z - pieces[b].box.min.z) };
}
/* the live preview of the editor: a GLB already in the plate's axes, one mesh per piece */
export function show(scene) {
  const pieces = []; scene.updateMatrixWorld(true);
  scene.traverse(o => { if (!o.isMesh) return; const geo = o.geometry.index ? o.geometry.toNonIndexed() : o.geometry.clone(); geo.applyMatrix4(o.matrixWorld); geo.computeVertexNormals(); geo.computeBoundingBox();
    pieces.push({ file: o.name, name: nice(o.name || `Pièce ${pieces.length + 1}`), geo, box: geo.boundingBox, size: geo.boundingBox.getSize(new THREE.Vector3()).toArray(), out: new THREE.Vector3() }); });
  // same point of view on the new sizes: the model may be elsewhere on the plate, and bigger
  const eye = [v.cam.position.clone().sub(v.ctl.target), fab.R, v.ctl.autoRotate]; Object.assign(fab, finish(pieces)); build(); v.cam.position.copy(v.ctl.target).addScaledVector(eye[0], fab.R / eye[1]); v.ctl.autoRotate = eye[2];
  pose();
}
export function build() {
  if (v.root) { v.sc.remove(v.root); v.root.traverse(o => { o.geometry?.dispose(); o.material?.dispose?.(); }); }
  const root = v.root = new THREE.Group(), box = new THREE.Box3(); fab.pieces.forEach(p => box.union(p.box));
  const c = box.getCenter(new THREE.Vector3()), d = box.getSize(new THREE.Vector3()), R = d.length() / 2 || 50, W = Math.max(Math.hypot(d.x, d.y) * .62, R * .45);
  fab.floor = box.min.z; fab.top = box.max.z; fab.R = R; fab.c = c; fab.d = d; fab.box = box;
  fab.pieces.forEach(p => {
    const mat = new THREE.MeshStandardMaterial({ vertexColors: !!p.geo.attributes.color, color: p.geo.attributes.color ? 0xffffff : 0xd7dbe2, roughness: .6, side: THREE.DoubleSide, clippingPlanes: [v.clip] });
    p.mesh = new THREE.Mesh(p.geo, mat); p.mesh.castShadow = p.mesh.receiveShadow = true; root.add(p.mesh);
    const o = p.box.getCenter(new THREE.Vector3()).sub(c), far = [o.x / (d.x || 1), o.y / (d.y || 1), o.z / (d.z || 1)], m = far.map(Math.abs), ax = m.indexOf(Math.max(...m));
    if (m[ax] > .02) p.out.setComponent(ax, Math.sign(far[ax]) * R * (.1 + m[ax] * .55));   // straight along one axis, the way it slides in
  });
  const disc = new THREE.Mesh(new THREE.CylinderGeometry(W, W * 1.03, R * .05, 96), new THREE.MeshStandardMaterial({ color: 0x2c2d31, roughness: .9 }));
  disc.rotation.x = Math.PI / 2; disc.position.set(c.x, c.y, box.min.z - R * .026); disc.receiveShadow = true; root.add(disc); fab.disc = disc;
  v.sc.add(root); v.sun.position.set(c.x + R * 1.6, c.y - R * 2, c.z + R * 3); v.sun.target.position.copy(c);
  Object.assign(v.sun.shadow.camera, { left: -R * 2, right: R * 2, top: R * 2, bottom: -R * 2, near: R * .1, far: R * 9 }); v.sun.shadow.camera.updateProjectionMatrix();
  v.ctl.target.copy(c); v.cam.position.set(c.x + R * 2.4, c.y - R * 3.9, c.z + R * 1.7); v.cam.near = R / 50; v.cam.far = R * 40; v.fit(); v.cam.updateProjectionMatrix(); v.ctl.autoRotate = !calm.matches;
}
/* one small picture per piece, taken with the same renderer */
function thumbs() {
  const cam = new THREE.PerspectiveCamera(30, 1, 1, 9000); cam.up.set(0, 0, 1); v.r.setPixelRatio(1); v.r.setSize(120, 120, false); v.clip.constant = 1e6; fab.disc.visible = false;
  const snap = (box, only) => {
    const c = box.getCenter(new THREE.Vector3()), R = box.getSize(new THREE.Vector3()).length() / 2 || 10; cam.position.set(c.x + R * 1.9, c.y - R * 3, c.z + R * 1.7); cam.near = R / 20; cam.far = R * 20; cam.lookAt(c); cam.updateProjectionMatrix();
    fab.pieces.forEach(p => { p.mesh.position.set(0, 0, 0); p.mesh.visible = !only || p === only; }); v.r.render(v.sc, cam); return v.r.domElement.toDataURL('image/png');
  };
  const whole = new THREE.Box3(); fab.pieces.forEach(p => whole.union(p.box));
  fab.pieces.forEach((p, i) => { p.img = i < 40 ? snap(p.box, p) : ''; }); fab.img = snap(whole);
  fab.disc.visible = true; v.r.setPixelRatio(Math.min(devicePixelRatio || 1, 2)); v.fit();
}

/* ---- the steps ---- */
const doneKey = () => 'cc2-fab:' + fab.f.name;
const done = () => { try { return JSON.parse(localStorage.getItem(doneKey()) || '{}'); } catch { return {}; } };
function shopping() {   // what must be at hand before starting, from the colours and the plan
  const rows = (analysis?.colours || []).map(c => { const t = trays[mapping[c.index]], g = needs[c.index];
    return { sw: t?.hex || c.hex, ok: !!t, txt: `${t ? t.name || 'Bobine ' + mapping[c.index] : 'Filament ' + colourName(c.hex).toLowerCase()}${g ? ' · ' + fmtG(g) : ''}`, sub: t ? `chargé, bobine ${mapping[c.index]}` : 'à charger ou à acheter' }; });
  if (fab.plan) rows.push({ txt: 'Colle cyanoacrylate ou époxy', sub: 'pour les plans de coupe' });
  if ($('supports').value !== 'aucun') rows.push({ txt: 'Pince coupante', sub: 'seulement si des supports sont ajoutés' });
  return rows;
}
function makeSteps() {
  const n = fab.pieces.length, gc = files.filter(x => x.ext === 'gcode' && x.source === fab.f.name).sort((a, b) => b.mtime - a.mtime), s = [];
  s.push({ k: 'prep', t: 'Préparer le matériel', kind: 'prep', items: shopping() });
  if (fab.plan && !fab.plan.blind) {
    fab.pieces.forEach((p, i) => s.push({ k: 'p' + i, t: `Imprimer la pièce ${i + 1}`, kind: 'print', only: i, img: p.img, sub: sizeTxt(p.size, 0), g: gc.find(x => x.piece === p.file) }));
    if (fab.plan.pins) s.push({ k: 'pins', t: `Imprimer ${fab.plan.pins} cheville${fab.plan.pins > 1 ? 's' : ''}`, kind: 'pins', sub: fab.plan.pins > 1 ? 'elles alignent les pièces' : 'elle aligne les pièces', g: gc.find(x => /cheville/i.test(x.piece || x.name)) });
  } else s.push({ k: 'p', t: n > 1 ? `Imprimer les ${n} pièces` : 'Imprimer la pièce', kind: 'print', img: fab.img, sub: n > 1 ? 'ensemble, sur le même plateau' : sizeTxt(fab.pieces[0].size, 0), g: gc.find(x => !x.piece) });
  s.push({ k: 'off', t: n > 1 ? 'Décoller les pièces' : 'Décoller la pièce', kind: 'off', img: fab.img, sub: 'plateau sous 35 °C, puis plie doucement la plaque' });
  if (n > 1) s.push({ k: 'asm', t: 'Assembler le tout', kind: 'asm', img: fab.img, sub: fab.joined ? (fab.plan ? 'à blanc d\'abord, puis avec un point de colle' : '') : 'le fichier montre les pièces posées à plat, pas leur place finale' });
  fab.steps = s;
}
export function pose() {
  if (mode === 'edit') return poseEdit(); if (mode === 'try') return poseTry();
  const i = clamp(Math.floor(at), 0, fab.steps.length - 1), t = clamp(at - i), s = fab.steps[i], span = fab.top - fab.floor;
  v.clip.constant = 1e6;
  fab.pieces.forEach((p, n) => {
    p.mesh.visible = isolated < 0 ? s.only == null || s.only === n : isolated === n; p.mesh.position.set(0, 0, 0);
    if (isolated >= 0) return;
    if (s.kind === 'asm' && fab.joined) {   // one after the other, the lowest first
      const order = fab.order.indexOf(n), N = fab.pieces.length, w = 1 / Math.min(N, 6), from = N > 1 ? order / (N - 1) * (1 - w) : 0;
      p.mesh.position.copy(p.out).multiplyScalar(1 - ease(clamp((t - from) / w)));
    } else if (s.kind === 'off') p.mesh.position.z = Math.sin(ease(t) * Math.PI) * span * .16;
  });
  if (s.kind === 'print' && isolated < 0) { const b = s.only == null ? { min: fab.floor, max: fab.top } : { min: fab.pieces[s.only].box.min.z, max: fab.pieces[s.only].box.max.z };
    v.clip.constant = b.min + (b.max - b.min) * (t > .995 ? 1.01 : Math.max(.02, ease(t)));
  }
  const r = $('fab-range'); r.value = Math.round(at * 1000); r.setAttribute('aria-valuetext', s.t);
  [...$('fab-seg').children].forEach((e, n) => { e.firstElementChild.style.width = clamp(at - n) * 100 + '%'; });
  if (fab.shown !== i) { fab.shown = i; head(i); }
}
function head(i) {
  const s = fab.steps[i], N = fab.steps.length;
  $('fab-n').textContent = `Étape ${i + 1} sur ${N}`; $('fab-t').textContent = s.t; $('fab-prev').disabled = !i; $('fab-next').disabled = i === N - 1;
  document.querySelectorAll('#fab-list .fab-row[data-i]').forEach(r => { const on = +r.dataset.i === i; r.classList.toggle('on', on); if (on) { r.setAttribute('aria-current', 'step'); r.scrollIntoView({ block: 'nearest' }); } else r.removeAttribute('aria-current'); });
}
function go(i, still) { isolated = -1; at = clamp(i, 0, fab.steps.length - 1); playing = !still && !calm.matches; if (!playing) at += .9999; $('fab-iso').hidden = true; pose(); }

/* ---- the list ---- */
function actions(s) {
  if (s.kind === 'prep') return `<ul class="fab-need">${s.items.map(x => `<li>${x.sw ? `<i style="background:${esc(x.sw)}"></i>` : '<i class="tool"></i>'}<span>${esc(x.txt)}</span><small class="${x.ok === false ? 'miss' : ''}">${esc(x.sub)}</small></li>`).join('')}</ul><button class="btn" data-fab="copy">Copier la liste</button>`;
  if (s.kind === 'print' || s.kind === 'pins') return s.g ? `<button class="btn primary" data-send="start" data-file="${esc(s.g.name)}" ${ctx.control ? '' : 'disabled'}>${svg('play')}Imprimer</button><button class="btn" data-queue="${esc(s.g.name)}">Mettre en file</button>`
    : `<button class="btn primary" data-fab="slice">${svg('layers')}Régler et trancher</button>${s.kind === 'print' && s.only != null ? `<button class="btn" data-stl="${s.only}">${svg('download')}STL</button>` : ''}`;
  if (s.kind === 'asm') return `<button class="btn" data-fab="ask">${svg('ia')}Demander les étapes à l'assistant</button>`;
  return '';
}
function render() {
  if (mode !== 'fab') return;
  const d = done(), tab = $('fab').dataset.tab;
  document.querySelectorAll('#fab [data-fabtab]').forEach(b => { b.classList.toggle('on', b.dataset.fabtab === tab); b.setAttribute('aria-pressed', b.dataset.fabtab === tab); });
  $('fab-list').innerHTML = tab === 'pieces' ? fab.pieces.map((p, i) => `<div class="fab-row ${isolated === i ? 'on' : ''}"><button class="fab-pic" data-iso="${i}" aria-label="Voir ${esc(p.name)}">${p.img ? `<img src="${p.img}" alt="">` : svg('cube')}</button>
      <div><button class="fab-h" data-iso="${i}">${esc(p.name)}</button><small>${sizeTxt(p.size, 0)}</small></div><button class="btn" data-stl="${i}" title="Télécharger cette pièce seule">${svg('download')}STL</button></div>`).join('')
    : fab.steps.map((s, i) => `<div class="fab-row ${d[s.k] ? 'done' : ''}" data-i="${i}"><button class="fab-pic" data-go="${i}" aria-label="Voir l'étape ${i + 1}">${s.img ? `<img src="${s.img}" alt="">` : svg(s.kind === 'prep' ? 'spool' : 'box')}</button>
      <div><button class="fab-h" data-go="${i}">${esc(s.t)}</button>${s.sub || s.g ? `<small>${[s.g?.temps && dur(durSec(s.g.temps)), s.g?.g && fmtG(s.g.g), s.sub].filter(Boolean).map(esc).join(' · ')}</small>` : ''}<div class="fab-act">${actions(s)}</div></div>
      <label class="fab-ok" title="Marquer comme fait"><input type="checkbox" data-ok="${s.k}" ${d[s.k] ? 'checked' : ''} aria-label="${esc(s.t)} : fait"><span>${svg('check')}</span></label></div>`).join('');
  bindSend();
  fab.shown = -1; pose();
}
function stl(p) {   // one piece alone, standing on z = 0
  const a = p.geo.attributes.position, n = a.count / 3, b = new DataView(new ArrayBuffer(84 + n * 50)), q = p.box, c = [(q.min.x + q.max.x) / 2, (q.min.y + q.max.y) / 2, q.min.z]; b.setUint32(80, n, true);
  for (let t = 0; t < n; t++) for (let k = 0; k < 3; k++) for (let x = 0; x < 3; x++) b.setFloat32(84 + t * 50 + 12 + k * 12 + x * 4, a.array[(t * 3 + k) * 3 + x] - c[x], true);
  const u = URL.createObjectURL(new Blob([b], { type: 'model/stl' })), l = Object.assign(document.createElement('a'), { href: u, download: `${nice(fab.f.name)} - ${p.name}.stl` }); l.click(); setTimeout(() => URL.revokeObjectURL(u), 5000);
}
async function copy(txt) {
  try { await navigator.clipboard.writeText(txt); } catch {   // plain http from the phone: no clipboard API
    const a = Object.assign(document.createElement('textarea'), { value: txt }); $('fab').append(a); a.select(); document.execCommand('copy'); a.remove();
  }
  toast('Liste copiée', 'ok');
}
function ask(text) {
  $('fab').close(); if ($('chat-sec').classList.contains('folded')) $('chat-fold').click();
  $('chat-in').value = text; $('chat-in').focus();
}

export async function setMode(m) {
  if (mode !== m) { leaveMode(mode); if (fab?.steps && stale()) return open(m); }   // the preview of unsaved sizes is not the model
  mode = m; $('fab').dataset.vue = m; playing = false; isolated = -1; $('fab-iso').hidden = true; $('fab-panel').innerHTML = '';
  document.querySelectorAll('[data-fabmode]').forEach(b => { const on = b.dataset.fabmode === m; b.classList.toggle('on', on); b.setAttribute('aria-pressed', on); });
  if (!fab?.steps) return;
  if (m === 'fab') { render(); go(Math.floor(at)); } else { v.clip.constant = 1e6; v.clip.normal.set(0, 0, -1); await (m === 'edit' ? panelEdit() : panelTry()); pose(); }
}
document.querySelectorAll('[data-fabmode]').forEach(b => b.onclick = () => setMode(b.dataset.fabmode));
export const reopen = () => open(mode);
$('fab-open').onclick = () => open('fab'); $('edit-open').onclick = () => open('edit'); $('try-open').onclick = () => open('try');
async function open(want) {
  if (!sel || sel.ext === 'gcode') return;
  const f = sel, my = ++seq; leaveMode(mode); stale(); fab = null; playing = false; isolated = -1;
  $('fab').dataset.tab = 'steps'; $('fab-title').textContent = nice(f.name); $('fab-list').innerHTML = ''; $('fab-seg').innerHTML = ''; $('fab-n').textContent = ''; $('fab-t').textContent = 'Lecture des pièces…'; $('fab-note').hidden = true; $('fab').classList.add('wait'); $('fab-dim').textContent = ''; setMode(want); if (!$('fab').open) $('fab').showModal();
  try {
    v = v || viewer(); if (v.root) v.root.visible = false;
    for (let i = 0; i < 40 && info?.file !== f.name && my === seq; i++) await new Promise(r => setTimeout(r, 200));   // the model was just picked: its sizes and colours are still coming
    const got = await load(f); if (my !== seq) return;
    fab = got;
    build(); thumbs(); makeSteps();
    $('fab-range').max = fab.steps.length * 1000 - 1; $('fab-seg').innerHTML = fab.steps.map(() => '<i><b></b></i>').join('');
    $('fab-note').hidden = !fab.plan?.blind; $('fab').classList.remove('wait');
    const d = done(), next = fab.steps.findIndex(s => !d[s.k]); at = Math.max(0, next); render(); if (mode === 'fab') go(at); else await setMode(mode);
  } catch (e) { if (my === seq) { $('fab-t').textContent = 'Vue impossible : ' + e.message; $('fab-dim').textContent = $('fab-t').textContent; } }
}
$('fab').addEventListener('close', () => { seq++; playing = false; leaveMode(mode); });
$('fab-range').oninput = e => { if (!fab) return; playing = false; isolated = -1; $('fab-iso').hidden = true; at = +e.target.value / 1000; pose(); };
$('fab-prev').onclick = () => fab && go(Math.floor(at) - 1); $('fab-next').onclick = () => fab && go(Math.floor(at) + 1);
$('fab-replay').onclick = () => fab && go(Math.floor(at));
$('fab-edit').onclick = () => ask('');
$('fab-iso').onclick = () => { isolated = -1; $('fab-iso').hidden = true; render(); };
document.querySelectorAll('#fab [data-fabtab]').forEach(b => b.onclick = () => { if (!fab) return; $('fab').dataset.tab = b.dataset.fabtab; isolated = -1; $('fab-iso').hidden = true; render(); });
$('fab-list').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b || !fab) return;
  if (b.dataset.go) go(+b.dataset.go);
  else if (b.dataset.iso) { isolated = isolated === +b.dataset.iso ? -1 : +b.dataset.iso; $('fab-iso').hidden = isolated < 0; playing = false; render(); }
  else if (b.dataset.stl) stl(fab.pieces[b.dataset.stl]);
  else if (b.dataset.fab === 'copy') copy(`${nice(fab.f.name)}\n` + fab.steps[0].items.map(x => `- ${x.txt} (${x.sub})`).join('\n'));
  else if (b.dataset.fab === 'ask') ask('Explique-moi, étape par étape, comment assembler les pièces de ce modèle.');
  else if (b.dataset.fab === 'slice') { $('fab').close(); document.querySelector('#mnav [data-m="prep"]')?.click(); document.querySelector('#steps [data-step="i"]').click(); }
});
$('fab-list').addEventListener('change', e => {
  const k = e.target.dataset.ok; if (!k) return; const d = done(); if (e.target.checked) d[k] = 1; else delete d[k];
  try { localStorage.setItem(doneKey(), JSON.stringify(d)); } catch { /* private window */ }
  e.target.closest('.fab-row').classList.toggle('done', e.target.checked);
  const i = fab.steps.findIndex(s => s.k === k); if (e.target.checked && i === Math.floor(at) && i < fab.steps.length - 1) go(i + 1);
});
