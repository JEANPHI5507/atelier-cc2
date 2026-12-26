import * as THREE from 'three';
import { GLTFLoader } from '../vendor/addons/GLTFLoader.js';
import { $, api, esc, nice, sizeTxt, toast } from './core.js';
import { build, fab, isMode, pose, reopen, setMode, show, v } from './fabriquer.js';
import { files, info, loadFiles, rotatedSize, select } from './lab.js';

/* The two other tabs of the 3D window: « Éditeur » (the sizes, and the inside) and « Essayer » (the object in real
   life: day or night, a lamp in it, the spools' colours, next to a can, in a photo of the room). */
const svg = id => `<svg class="i"><use href="#i-${id}"/></svg>`;
const mm = n => (Math.round(n * 10) / 10).toString().replace('.', ',');
const slider = (id, label, lo, hi, step, val, unit) => `<div class="fab-sl"><label for="${id}">${label}</label><output id="${id}-o">${mm(val)}${unit}</output><input id="${id}" type="range" min="${lo}" max="${hi}" step="${step}" value="${val}" data-u="${unit}"></div>`;
const say = el => { const o = $(el.id + '-o'); if (o) o.textContent = mm(+el.value) + el.dataset.u; };
const dims = () => { $('fab-dim').textContent = sizeTxt(fab.d.toArray().map((x, i) => x * E.k[i]), 1).replace(/,0\b/g, ''); };

/* ---------------- Éditeur ---------------- */
const E = { rec: null, k: [1, 1, 1], axis: 'x', cut: 100, gap: 0, seq: 0, timer: 0, spools: null, dirty: false };
export function poseEdit() {
  const ax = 'xyz'.indexOf(E.axis), lo = fab.box.min.toArray()[ax], hi = fab.box.max.toArray()[ax], c = fab.c.toArray(), z0 = fab.floor;
  v.root.scale.set(...E.k); v.root.position.set(c[0] * (1 - E.k[0]), c[1] * (1 - E.k[1]), z0 * (1 - E.k[2]));   // grows from its base
  fab.pieces.forEach(p => { p.mesh.visible = true; p.mesh.position.copy(p.out).multiplyScalar(E.gap / 100); });
  const at = lo + (hi - lo) * E.cut / 100, w = at * E.k[ax] + v.root.position.getComponent(ax), n = [0, 0, 0]; n[ax] = -1;
  v.clip.normal.set(...n); v.clip.constant = E.cut >= 100 ? 1e6 : w; dims();
}
function values() {
  const o = {}; document.querySelectorAll('#fab-panel [data-p]').forEach(el => { const n = el.dataset.p; o[n] = el.type === 'checkbox' ? el.checked : el.dataset.photo != null ? E.rec.values[n] : el.type === 'range' ? +el.value : el.value; });
  return o;
}
const field = p => { const id = 'ed-' + p.name, val = E.rec.values[p.name], u = p.unit ? ' ' + p.unit : '';
  if (p.kind === 'choice') return `<div class="field"><label for="${id}">${esc(p.label)}</label><select id="${id}" data-p="${p.name}">${p.options.map(([a, b]) => `<option value="${esc(a)}" ${a === val ? 'selected' : ''}>${esc(b)}</option>`).join('')}</select></div>`;
  if (p.kind === 'bool') return `<div class="switch"><label for="${id}">${esc(p.label)}</label><input id="${id}" type="checkbox" data-p="${p.name}" ${val ? 'checked' : ''}></div>`;
  if (p.kind === 'text') return `<div class="field"><label for="${id}">${esc(p.label)}</label><textarea id="${id}" rows="2" data-p="${p.name}">${esc(val)}</textarea></div>`;
  if (p.kind === 'image') return `<div class="field"><label for="${id}">${esc(p.label)}</label><input id="${id}" type="file" accept="image/*" data-p="${p.name}" data-photo></div>`;
  return slider(id, esc(p.label), p.lo, p.hi, p.kind === 'int' ? 1 : p.hi - p.lo > 20 ? .5 : .05, val, u).replace('type="range"', `type="range" data-p="${p.name}"`); };

export async function panelEdit() {
  Object.assign(E, { k: [1, 1, 1], cut: 100, gap: 0, dirty: false }); const f = fab.f;
  E.rec = await api(`/models/${encodeURIComponent(f.name)}/recette`).catch(() => null); if (!E.rec?.key) E.rec = null;
  if (fab?.f !== f || !isMode('edit')) return;
  const many = fab.pieces.length > 1, r = E.rec;
  $('fab-panel').innerHTML = (r ? `<section><div class="fab-h3"><h3>${esc(r.title)}</h3>${r.versions.length > 1 ? `<select id="ed-ver" aria-label="Version">${r.versions.map(x => `<option value="${esc(x.name)}" ${x.name === f.name ? 'selected' : ''}>Version ${x.version}</option>`).join('')}</select>` : `<span class="note">Version ${r.version}</span>`}</div>
      ${r.params.map(field).join('')}<p class="note bad" id="ed-err" hidden></p>
      <div class="fab-act"><button class="btn primary" id="ed-save" disabled>Enregistrer comme version ${Math.max(...r.versions.map(x => x.version)) + 1}</button><button class="btn" id="ed-back" disabled>Annuler</button></div></section>`
    : fab.plan ? `<section><h3>Dimensions</h3><p class="note">Ce modèle est plus grand que le plateau : il sera découpé. Change sa hauteur dans Réglages, la découpe suivra.</p></section>`
    : `<section><h3>Dimensions</h3>${slider('ed-all', 'Taille', 10, 300, 1, 100, ' %')}${slider('ed-x', 'Largeur', 25, 300, 1, 100, ' %') + slider('ed-y', 'Profondeur', 25, 300, 1, 100, ' %') + slider('ed-z', 'Hauteur', 25, 300, 1, 100, ' %')}
      <p class="note" id="ed-err" hidden></p><div class="fab-act"><button class="btn primary" id="ed-apply" disabled>Garder cette taille</button><button class="btn" id="ed-back" disabled>Annuler</button></div></section>`)
    + `<section><h3>Voir l'intérieur</h3><div class="seg" id="ed-axis">${[['x', 'De côté'], ['y', 'De face'], ['z', 'De haut']].map(([a, t]) => `<button type="button" data-ax="${a}" class="${E.axis === a ? 'on' : ''}">${t}</button>`).join('')}</div>${slider('ed-cut', 'Coupe', 2, 100, 1, 100, ' %')}${many ? slider('ed-gap', 'Écarter les pièces', 0, 100, 1, 0, ' %') : ''}</section>
    <section><h3>Aller plus loin</h3><div class="fab-act"><button class="btn" data-ed="ask">${svg('ia')}Demander à l'assistant</button><button class="btn" data-ed="shape">${svg('cube')}Percer ou ajouter</button><button class="btn" data-ed="text">${svg('text')}Ajouter un texte</button>${r ? '' : `<button class="btn" data-ed="make">${svg('plus')}Créer sur mesure</button>`}</div></section>`;
  if (r && !E.spools) api('/canvas/bobines').then(l => { E.spools = [1, 2, 3, 4].map(s => l.find(t => t.slot === s)?.hex || ''); }).catch(() => {});
}
const changed = on => { E.dirty = on; ['ed-save', 'ed-apply', 'ed-back'].forEach(id => { if ($(id)) $(id).disabled = !on; }); };
function sizes(el) {
  const was = Math.max(1, ...E.k);
  const g = id => +$(id)?.value || 100;
  if (el.id === 'ed-all') ['ed-x', 'ed-y', 'ed-z'].forEach(id => { if ($(id)) { $(id).value = el.value; say($(id)); } });
  E.k = $('ed-x') ? [g('ed-x') / 100, g('ed-y') / 100, g('ed-z') / 100] : [g('ed-all') / 100, g('ed-all') / 100, g('ed-all') / 100];
  const big = Math.max(...fab.d.toArray().map((x, i) => x * E.k[i])) > 256; $('ed-err').hidden = !big; $('ed-err').textContent = 'Plus grand que le plateau : la pièce sera découpée.';
  changed(E.k.some(x => x !== 1)); pose();
  // step back as it grows, so that it stays whole on screen
  const eye = v.cam.position.clone().sub(v.ctl.target).multiplyScalar(Math.max(1, ...E.k) / was); v.ctl.target.set(fab.c.x, fab.c.y, fab.floor + fab.d.z * E.k[2] / 2); v.cam.position.copy(v.ctl.target).add(eye);
}
async function redraw() {
  const my = ++E.seq, r = E.rec, vals = values();
  try {
    const res = await fetch(`/lab/api/parametric/${r.key}/preview`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...vals, _couleurs: E.spools || [] }) });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
    const g = await new GLTFLoader().parseAsync(await res.arrayBuffer(), ''); if (my !== E.seq || !isMode('edit') || E.rec !== r) return;
    show(g.scene); $('ed-err').hidden = true; changed(true);
  } catch (e) { if (my === E.seq && $('ed-err')) { $('ed-err').hidden = false; $('ed-err').textContent = e.message; $('ed-save').disabled = true; } }
}
async function save(b) {
  b.disabled = true;
  try {
    const got = await api(`/parametric/${E.rec.key}?base=${encodeURIComponent(fab.f.name)}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(values()) });
    toast(`Version ${got.version} enregistrée : ${nice(got.name)}`, 'ok'); await go(got.name);
  } catch (e) { toast(e.message, 'bad'); b.disabled = false; }
}
async function go(name) { await loadFiles(); const f = files.find(x => x.name === name); if (!f) return; select(f); reopen(); }
function photo(inp) {
  const file = inp.files[0]; if (!file) return; const img = new Image();
  img.onload = () => { const k = Math.min(1, 700 / Math.max(img.width, img.height)), c = document.createElement('canvas'); c.width = Math.round(img.width * k); c.height = Math.round(img.height * k); c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
    E.rec.values[inp.dataset.p] = c.toDataURL('image/jpeg', .9); URL.revokeObjectURL(img.src); redraw(); };
  img.src = URL.createObjectURL(file);
}

/* ---------------- Essayer ---------------- */
const THINGS = { '': 'Rien', canette: 'Canette', telephone: 'Téléphone', carte: 'Carte', piece: '2 €' };
const T = { day: 100, lamp: '', power: 60, warm: 40, thing: '', who: -1, tint: {}, trays: null, photo: '', stage: null, light: null, cube: null, on: { value: 0 } };
const U = { uOn: T.on, uThick: { value: null }, uAt: { value: new THREE.Vector3() }, uR: { value: 1 }, uLamp: { value: new THREE.Color() } };
/* Light through plastic: from the lamp, how many mm of it lie in each direction, measured by the graphics card on a
   cube around the lamp (distance of every face it leaves minus distance of every face it enters). The skin then
   glows by what is left after that thickness; a dark filament stops the light sooner. */
function glow(mat) {
  mat.onBeforeCompile = sh => {
    Object.assign(sh.uniforms, U);
    sh.fragmentShader = 'uniform float uOn, uR; uniform samplerCube uThick; uniform vec3 uAt, uLamp;\n' + sh.fragmentShader.replace('#include <emissivemap_fragment>', `#include <emissivemap_fragment>
      if (uOn > .5) { vec3 ray = (inverse(viewMatrix) * vec4(-vViewPosition, 1.)).xyz - uAt, nw = inverseTransformDirection(normal, viewMatrix);
        float far = length(ray), lum = dot(diffuseColor.rgb, vec3(.2126, .7152, .0722)), mmT = max(textureCube(uThick, ray).r, .2);
        totalEmissiveRadiance += uLamp * (diffuseColor.rgb * .85 + .15 * lum) * exp(-mmT * mix(4., .55, smoothstep(0., .6, lum))) * smoothstep(0., .3, dot(nw, ray / far)) * 2. / (1. + far * far / (uR * uR * .4)); }`);
  };
  mat.customProgramCacheKey = () => 'glow'; mat.needsUpdate = true;
}
const thickMat = new THREE.ShaderMaterial({ side: THREE.DoubleSide, depthTest: false, depthWrite: false, transparent: true, blending: THREE.CustomBlending, blendEquation: THREE.AddEquation, blendSrc: THREE.OneFactor, blendDst: THREE.OneFactor, uniforms: { uAt: U.uAt },
  vertexShader: 'varying vec3 vP; void main() { vec4 p = modelMatrix * vec4(position, 1.); vP = p.xyz; gl_Position = projectionMatrix * viewMatrix * p; }',
  fragmentShader: 'varying vec3 vP; uniform vec3 uAt; void main() { float d = distance(vP, uAt); gl_FragColor = vec4(gl_FrontFacing ? -d : d, 0., 0., 1.); }' });
function measure() {   // once per place of the lamp: it does not depend on where one looks from
  if (!T.cube) {
    const gl = v.r.getContext(), full = ['EXT_color_buffer_float', 'EXT_float_blend', 'OES_texture_float_linear'].every(x => gl.getExtension(x));
    T.cube = new THREE.WebGLCubeRenderTarget(512, { type: full ? THREE.FloatType : THREE.HalfFloatType, minFilter: THREE.LinearFilter, magFilter: THREE.LinearFilter, generateMipmaps: false, depthBuffer: false });
  }
  const sc = new THREE.Scene(), eye = new THREE.CubeCamera(.05, fab.R * 12, T.cube), was = v.r.getClearAlpha(); fab.pieces.forEach(p => sc.add(new THREE.Mesh(p.geo, thickMat)));
  eye.position.copy(U.uAt.value); v.r.setClearAlpha(0); eye.update(v.r, sc); v.r.setClearAlpha(was); U.uThick.value = T.cube.texture; U.uR.value = fab.R;
}
function thing(k) {
  const M = (c, r = .5, m = 0) => new THREE.MeshStandardMaterial({ color: c, roughness: r, metalness: m }), g = new THREE.Group(), add = (geo, mat, x = 0, y = 0, z = 0, rx = 0) => { const o = new THREE.Mesh(geo, mat); o.position.set(x, y, z); o.rotation.x = rx; o.castShadow = o.receiveShadow = true; g.add(o); };
  if (k === 'canette') { add(new THREE.CylinderGeometry(33, 33, 100, 64), M(0xb9bcc2, .35, .4), 0, 0, 57, Math.PI / 2); add(new THREE.CylinderGeometry(27, 33, 8, 64), M(0xd5d7db, .3, .5), 0, 0, 111, Math.PI / 2); add(new THREE.CylinderGeometry(33, 26, 7, 64), M(0xd5d7db, .3, .5), 0, 0, 3.5, Math.PI / 2); g.userData.w = 66; }
  if (k === 'telephone') { add(new THREE.BoxGeometry(72, 8, 150), M(0x1d1e22, .4), 0, 0, 75); add(new THREE.BoxGeometry(67, .4, 144), M(0x3c4250, .15), 0, -4.1, 75); g.userData.w = 72; }
  if (k === 'carte') { add(new THREE.BoxGeometry(85.6, .8, 54), M(0x3f6f8f, .4), 0, 0, 27); add(new THREE.BoxGeometry(12, .3, 9), M(0xd8b45a, .3, .6), -26, -.5, 31); g.userData.w = 86; }
  if (k === 'piece') { add(new THREE.CylinderGeometry(12.9, 12.9, 2.2, 64), M(0xc9ccd1, .35, .6), 0, 0, 12.9); add(new THREE.CylinderGeometry(9.2, 9.2, 2.4, 64), M(0xd2ab5c, .35, .6), 0, 0, 12.9); g.userData.w = 26; }
  return g;
}
function fade() {   // the table melts into the background instead of ending on a line
  const c = document.createElement('canvas'), g = c.getContext('2d'); c.width = c.height = 256; const l = g.createRadialGradient(128, 128, 30, 128, 128, 127); l.addColorStop(0, '#fff'); l.addColorStop(1, '#000'); g.fillStyle = l; g.fillRect(0, 0, 256, 256); return new THREE.CanvasTexture(c);
}
function stage() {   // the table, the lamp and the object next to it
  unstage(); const g = T.stage = new THREE.Group(), R = fab.R, c = fab.c;
  const table = new THREE.Mesh(new THREE.CircleGeometry(R * 7, 96), T.photo ? new THREE.ShadowMaterial({ opacity: .32 }) : new THREE.MeshStandardMaterial({ color: 0x8a7a68, roughness: .85, transparent: true, alphaMap: fade() }));
  table.position.set(c.x, c.y, fab.floor - R * .002); table.receiveShadow = true; g.add(table);
  if (T.thing) { const o = thing(T.thing), w = o.userData.w; o.position.set(fab.box.max.x + w / 2 + Math.max(8, R * .12), c.y, fab.floor); g.add(o); }
  T.light = new THREE.PointLight(0xffffff, 0, 0, 2); T.light.position.copy(c); if (T.lamp === 'derriere') T.light.position.y = fab.box.max.y + R * .5; g.add(T.light); v.sc.add(g);
  U.uAt.value.copy(T.light.position); if (T.lamp) measure();
}
function unstage() { if (!T.stage) return; v.sc.remove(T.stage); T.stage.traverse(o => { o.geometry?.dispose(); o.material?.alphaMap?.dispose(); o.material?.dispose?.(); }); T.stage = null; }
function paint() {
  fab.pieces.forEach((p, i) => { const t = T.tint[i] || T.tint[-1], m = p.mesh.material, own = !!p.geo.attributes.color;
    m.vertexColors = !t && own; m.color.set(t ? t.hex : own ? 0xffffff : 0xd7dbe2); const n = t?.name || ''; m.roughness = /silk|soie/i.test(n) ? .28 : /mat/i.test(n) ? .95 : .6; m.metalness = /silk|soie/i.test(n) ? .25 : 0; m.needsUpdate = true; });
}
export function poseTry() {
  v.clip.constant = 1e6; v.root.scale.set(1, 1, 1); v.root.position.set(0, 0, 0); fab.disc.visible = false;
  fab.pieces.forEach(p => { p.mesh.visible = true; p.mesh.position.set(0, 0, 0); });
  const day = T.day / 100, warm = new THREE.Color().setHSL(.09, .25 + T.warm / 125, .5 + .42 * (1 - T.warm / 130)), P = T.power / 60;
  v.hemi.intensity = .06 + 1.85 * day; v.sun.intensity = .04 + 2.1 * day; T.on.value = T.lamp ? 1 : 0;
  U.uLamp.value.copy(warm).multiplyScalar(2.4 * P); if (T.light) { T.light.color.copy(warm); T.light.intensity = T.lamp ? P * fab.R * fab.R * .9 : 0; }
  const h = $('fab-3d'); h.style.background = T.photo ? `center / cover no-repeat url("${T.photo}")` : `linear-gradient(rgb(${[24, 26, 32].map((n, i) => Math.round(n + ([196, 206, 214][i] - n) * day)).join()}), rgb(${[14, 14, 17].map((n, i) => Math.round(n + ([150, 146, 140][i] - n) * day)).join()}))`;
  $('fab-dim').textContent = sizeTxt(fab.d.toArray(), 1).replace(/,0\b/g, '');
}
const seg = (id, opts, cur) => `<div class="seg wrap" id="${id}" role="group">${opts.map(([a, t]) => `<button type="button" data-v="${a}" class="${a === cur ? 'on' : ''}" aria-pressed="${a === cur}">${t}</button>`).join('')}</div>`;
function swatches() {
  const cur = T.tint[T.who]?.hex; return `<button type="button" class="fab-sw own ${cur ? '' : 'on'}" data-hex="" title="Couleurs d'origine" aria-label="Couleurs d'origine"></button>`
    + (T.trays || []).map(t => `<button type="button" class="fab-sw ${t.hex === cur ? 'on' : ''}" data-hex="${esc(t.hex)}" data-name="${esc(t.name || t.filament || '')}" title="${esc(t.name || t.filament || '')}" aria-label="${esc(t.name || t.hex)}" style="background:${esc(t.hex)}"></button>`).join('');
}
export async function panelTry() {
  T.tint = {}; T.who = -1; const n = fab.f.name;
  if (T.file !== n) { T.file = n; T.lamp = /litho/i.test(n) ? 'derriere' : /lamp|\bled\b|veilleuse|photophore|abat.?jour/i.test(n) ? 'dedans' : ''; T.day = T.lamp ? 15 : 100; }
  const many = fab.pieces.length > 1 && fab.pieces.length < 13;
  $('fab-panel').innerHTML = `<section><h3>Lumière</h3>${slider('tr-day', 'Lumière de la pièce', 0, 100, 1, T.day, ' %')}<div class="field"><label id="tr-ll">Lampe</label>${seg('tr-lamp', [['', 'Éteinte'], ['dedans', 'Dedans'], ['derriere', 'Derrière']], T.lamp)}</div>
      <div id="tr-more" ${T.lamp ? '' : 'hidden'}>${slider('tr-power', 'Puissance', 10, 120, 1, T.power, ' %')}${slider('tr-warm', 'Ton chaud', 0, 100, 1, T.warm, ' %')}<p class="note">Calculé d'après l'épaisseur de plastique, comme si les parties pleines étaient imprimées à 100 % : un aperçu, pas une mesure.${info?.watertight === false ? ' Le maillage de ce modèle n\'est pas fermé, l\'éclairage peut être faux.' : ''}</p></div></section>
    <section><h3>Couleurs</h3>${many ? `<div class="field"><label for="tr-who">Pièce à colorer</label><select id="tr-who"><option value="-1">Toutes les pièces</option>${fab.pieces.map((p, i) => `<option value="${i}">${esc(p.name)}</option>`).join('')}</select></div>` : ''}<div class="fab-sws" id="tr-sw">${swatches()}</div><p class="note" id="tr-swn">Les bobines chargées dans le CANVAS.</p></section>
    <section><h3>Taille réelle, à côté de</h3>${seg('tr-thing', Object.entries(THINGS), T.thing)}</section>
    <section><h3>Chez toi</h3><p class="note">Prends en photo l'endroit prévu, puis tourne et déplace l'objet dessus. La photo reste sur cet appareil.</p><div class="fab-act"><label class="btn" for="tr-photo">${svg('camera')}Choisir une photo</label><input id="tr-photo" type="file" accept="image/*" hidden><button class="btn" id="tr-nophoto" ${T.photo ? '' : 'hidden'}>Retirer la photo</button><button class="btn" id="tr-snap">${svg('download')}Enregistrer l'image</button></div></section>`;
  fab.pieces.forEach(p => glow(p.mesh.material)); stage(); v.ctl.enablePan = true; frameTry();
  if (!T.trays) { T.trays = await api('/canvas/bobines').catch(() => null); if ($('tr-sw')) { $('tr-sw').innerHTML = swatches(); if (!T.trays?.length) $('tr-swn').textContent = 'Bobines non lues : l\'imprimante est injoignable.'; } }
}
function frameTry() {   // the object and what stands next to it, whole
  const box = fab.box.clone(); if (T.thing) { const o = T.stage.children[1]; o.updateMatrixWorld(true); box.union(new THREE.Box3().setFromObject(o)); }
  const c = box.getCenter(new THREE.Vector3()), r = box.getSize(new THREE.Vector3()).length() / 2, a = Math.tan(v.cam.fov * Math.PI / 360) * Math.min(1, v.cam.aspect), far = r / Math.sin(Math.atan(a)) * 1.05;
  v.ctl.target.copy(c); v.cam.position.copy(c).addScaledVector(new THREE.Vector3(.33, -.9, .27).normalize(), far);
}
/* back to the other tabs: their lights, no lamp, the model's own colours */
export function leaveMode(m) {
  E.seq++; clearTimeout(E.timer); if (!v || !fab?.pieces?.[0]?.mesh) return;
  if (m === 'try' && T.stage) { T.on.value = 0; unstage(); T.tint = {}; v.hemi.intensity = 1.9; v.sun.intensity = 2.1; $('fab-3d').style.background = ''; v.ctl.enablePan = false; fab.disc.visible = true; build(); }
  if (m === 'edit') { E.k = [1, 1, 1]; v.root.scale.set(1, 1, 1); v.root.position.set(0, 0, 0); v.clip.normal.set(0, 0, -1); v.clip.constant = 1e6; if (E.dirty && E.rec) reload = true; E.dirty = false; }
}
let reload = false;
async function snap() {
  const cv = document.createElement('canvas'), g = cv.getContext('2d'), s = v.r.domElement; v.r.render(v.sc, v.cam); cv.width = s.width; cv.height = s.height;
  if (T.photo) { const i = new Image(); i.src = T.photo; await i.decode(); const k = Math.max(cv.width / i.width, cv.height / i.height); g.drawImage(i, (cv.width - i.width * k) / 2, (cv.height - i.height * k) / 2, i.width * k, i.height * k); }
  else { const c = getComputedStyle($('fab-3d')).backgroundImage.match(/rgb\([^)]*\)/g) || ['#222', '#111'], l = g.createLinearGradient(0, 0, 0, cv.height); l.addColorStop(0, c[0]); l.addColorStop(1, c[1]); g.fillStyle = l; g.fillRect(0, 0, cv.width, cv.height); }
  g.drawImage(s, 0, 0); const a = Object.assign(document.createElement('a'), { download: `${nice(fab.f.name)} - essai.jpg`, href: cv.toDataURL('image/jpeg', .92) }); a.click();
}

/* ---------------- the panel's controls ---------------- */
$('fab-panel').addEventListener('input', e => {
  const el = e.target; if (!fab) return; if (el.type === 'range') say(el);
  if (el.dataset.p != null) { if (el.dataset.photo == null) { clearTimeout(E.timer); E.timer = setTimeout(redraw, 180); } return; }
  if (/^ed-(all|x|y|z)$/.test(el.id)) return sizes(el);
  if (el.id === 'ed-cut') { E.cut = +el.value; pose(); } else if (el.id === 'ed-gap') { E.gap = +el.value; pose(); }
  else if (/^tr-(day|power|warm)$/.test(el.id)) { T[el.id.slice(3)] = +el.value; pose(); }
});
$('fab-panel').addEventListener('change', e => {
  const el = e.target;
  if (el.dataset.photo != null) photo(el); else if (el.id === 'ed-ver') go(el.value);
  else if (el.id === 'tr-who') { T.who = +el.value; $('tr-sw').innerHTML = swatches(); }
  else if (el.id === 'tr-photo' && el.files[0]) { if (T.photo) URL.revokeObjectURL(T.photo); T.photo = URL.createObjectURL(el.files[0]); $('tr-nophoto').hidden = false; v.ctl.autoRotate = false; stage(); pose(); }
});
$('fab-panel').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b || !fab) return; const box = b.closest('.seg');
  if (box) { box.querySelectorAll('button').forEach(x => { x.classList.toggle('on', x === b); x.setAttribute('aria-pressed', x === b); }); }
  if (b.dataset.ax) { E.axis = b.dataset.ax; if (E.cut >= 100) { E.cut = 50; $('ed-cut').value = 50; say($('ed-cut')); } v.ctl.autoRotate = false; pose(); }
  else if (box?.id === 'tr-lamp') { T.lamp = b.dataset.v; $('tr-more').hidden = !T.lamp; if (T.lamp && T.day > 40) { T.day = 15; $('tr-day').value = 15; say($('tr-day')); } stage(); pose(); }
  else if (box?.id === 'tr-thing') { T.thing = b.dataset.v; stage(); frameTry(); pose(); }
  else if (b.dataset.hex != null) { if (b.dataset.hex) T.tint[T.who] = { hex: b.dataset.hex, name: b.dataset.name }; else if (T.who < 0) T.tint = {}; else delete T.tint[T.who]; if (T.who < 0 && b.dataset.hex) T.tint = { [-1]: T.tint[-1] }; $('tr-sw').innerHTML = swatches(); $('tr-swn').textContent = b.dataset.name || 'Couleurs d\'origine du modèle.'; paint(); }
  else if (b.id === 'tr-nophoto') { URL.revokeObjectURL(T.photo); T.photo = ''; b.hidden = true; stage(); pose(); }
  else if (b.id === 'tr-snap') snap();
  else if (b.id === 'ed-save') save(b);
  else if (b.id === 'ed-back') { changed(false); reopen(); }
  else if (b.id === 'ed-apply') {   // on top of the sizes the workshop already has: the sides follow the height, and the height is the final one
    const h = +$('height').value || rotatedSize(info?.size_mm || fab.d.toArray())[2];
    ['sx', 'sy'].forEach((id, i) => { $(id).value = Math.round((+$(id).value || 100) * E.k[i] / E.k[2] * 100) / 100; }); $('height').value = Math.round(h * E.k[2] * 10) / 10; $('sx').dispatchEvent(new Event('change')); $('height').dispatchEvent(new Event('input')); changed(false); toast('Taille gardée pour le tranchage', 'ok'); reopen(); }
  else if (b.dataset.ed) { $('fab').close(); if (b.dataset.ed === 'ask') { if ($('chat-sec').classList.contains('folded')) $('chat-fold').click(); $('chat-in').focus(); } else $({ shape: 'add-shape', text: 'add-text', make: 'make-open' }[b.dataset.ed]).click(); }
});
export const stale = () => { const r = reload; reload = false; return r; };
