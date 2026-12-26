import * as THREE from 'three';
import { GLTFLoader } from '../vendor/addons/GLTFLoader.js';
import { BUSY, STATE, api, ctl, ctx, dur, esc, fmtG, hm, nice, toast } from './core.js';
import { buildPaths } from './lab.js';
import { liveSpools, liveTrays, timeLeft } from './live.js';

/* Tableau de bord live : toutes les données viennent du serveur (/status, /canvas, /lab/api/*).
   Aucun chiffre en dur : si l'imprimante est injoignable, on l'affiche. */
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const get = async p => {
  const r = await fetch(p, { signal: AbortSignal.timeout?.(12000) });
  if (r.status === 401) { location.href = '/lab/login.html'; throw new Error('Code d\'accès requis'); }
  if (!r.ok) throw new Error(r.statusText);
  return r.json();
};
/* ---- état ---- */
const PAUSED = new Set([5, 6]);                                  // PAUSING / PAUSED (pycentauri)
let lastStatus = null;

const fmtT = t => (t == null ? '–' : Math.round(t) + '°');
const pct = (a, b) => (!b ? 0 : Math.max(0, Math.min(100, Math.round(100 * a / b))));

async function refresh() {
  let st = null;
  try { st = await get('/status'); } catch { st = null; }
  lastStatus = st;

  const [bob, queue, surv, events] = await Promise.allSettled([api('/bobines'), api('/queue'), api('/surveillance'), api('/events')]);
  await liveSpools(true);

  /* en-tête : progression (à 0 quand la machine est au repos) */
  const file = st && st.filename && st.filename !== '-' ? st.filename : null;
  const busy = st && BUSY.has(st.print_status);
  const prog = st && (busy || file) ? Math.round(st.progress || 0) : 0;
  loadModelFor(file);
  layerView(busy, file, st && st.layer && st.layer.current);
  const left = busy ? timeLeft(st) : 0, { trays, active } = liveTrays();
  $('#hero').classList.toggle('idle', !busy);
  $('#hello-pct').textContent = prog + ' %';
  $('#hello-name').textContent = !st ? 'Imprimante injoignable' : file ? nice(file) : 'Rien en cours'; $('#hello-name').title = file || '';
  $('#hello-eta').textContent = !st ? 'Allumée, et sur le même réseau ?' : STATE[st.print_status] || (busy ? 'En cours' : 'au repos');
  $('#hero-fg').style.width = prog + '%';
  $('#hero-layer').textContent = !busy || st.layer?.current == null ? '–' : st.layer.total ? `${st.layer.current} / ${st.layer.total}` : st.layer.current;
  $('#hero-left').textContent = left > 0 ? dur(left) : '–';
  $('#hero-end').textContent = left > 0 ? hm(Date.now() + left * 1000) : '–';
  const now = busy && trays.find(t => t.on && t.id === active);
  $('#hero-col').innerHTML = now ? `<i style="background:${now.colour}"></i>${esc(now.name || now.type || 'bobine ' + (now.pos + 1))}` : '–';
  $('#hero-go').hidden = !st || busy;

  /* températures */
  for (const [k, id] of [['nozzle', 'noz'], ['bed', 'bed'], ['chamber', 'cha']]) {
    const t = st?.temperatures?.[k];
    $('#t-' + id).textContent = fmtT(t?.actual);
    $('#t-' + id + '-t').textContent = t?.target ? ' / ' + fmtT(t.target) : '';
    $('#b-' + id).style.width = (t?.target ? pct(t.actual, t.target) : 0) + '%';
  }

  /* bobines : couleur lue dans le CANVAS, reste estimé par l'atelier */
  const stock = bob.status === 'fulfilled' ? bob.value.trays || [] : [], low = bob.value?.low_g;
  $('#d-spools').innerHTML = trays.length ? trays.slice(0, 4).map(t => {
    const k = stock.find(x => x.tray === t.pos), p = t.on && k?.poids_g ? pct(k.restant_g, k.poids_g) : 0, on = t.on && t.id === active && busy;
    return `<button class="spool${on ? ' now' : ''}${t.on ? '' : ' off'}" data-pos="${t.pos}">
      <svg viewBox="0 0 34 34" aria-hidden="true"><circle class="rim" cx="17" cy="17" r="15.5"/><circle class="fill" cx="17" cy="17" r="${t.on ? (6 + 8 * (k?.poids_g ? p / 100 : 1)).toFixed(1) : 0}" fill="${t.colour}"/><circle class="hub" cx="17" cy="17" r="3.500"/></svg>
      <span class="sp-n">${esc(t.on ? t.name || t.type || 'Bobine ' + (t.pos + 1) : 'Emplacement vide')}</span>
      <small>${t.on && k ? `${k.restant_g < low ? '⚠ ' : ''}${fmtG(k.restant_g)}` : t.on ? '' : '–'}</small></button>`; }).join('')
    : '<p class="note">CANVAS non détecté</p>';
  $$('#d-spools .spool').forEach(b => { b.title = 'Voir et corriger le stock'; b.onclick = () => document.getElementById('t-ui').click(); });

  /* file d'attente */
  const q = queue.status === 'fulfilled' ? queue.value : [];
  $('#q-count').textContent = String(q.length);

  /* file d'impression (liste) */
  const ql = $('#qlist');
  if (ql) {
    ql.innerHTML = '';
    if (file) {
      const li = document.createElement('li');
      li.className = 'on';
      li.innerHTML = `<span class="st run"></span><div><b></b><small>En cours · ${prog} %</small></div><div class="bar slim"><i style="width:${prog}%"></i></div>`;
      li.querySelector('b').textContent = nice(file);
      ql.appendChild(li);
    }
    q.slice(0, 4).forEach(n => {
      const li = document.createElement('li');
      li.innerHTML = `<span class="st wait"></span><div><b></b><small>En attente</small></div>`;
      li.querySelector('b').textContent = nice(n);
      ql.appendChild(li);
    });
    if (!ql.children.length) ql.innerHTML = '<li><span class="st wait"></span><div><b>File vide</b><small>« Ajouter à la file d\'attente » est sous chaque tranchage</small></div></li>';
  }

  /* surveillance */
  if ($('#ia-pill')) {
    const s = surv.status === 'fulfilled' ? surv.value : null;
    const live = s?.live || {};
    const on = s?.modele && live.en_cours;
    const etat = live.etat || 'ok';
    $('#ia-pill').textContent = !s?.modele ? 'Surveillance non installée' : on ? (etat === 'suspect' ? 'Raté possible' : 'Surveillée par l\'IA') : 'Surveillance prête';
    $('#ia-pill').className = 'pill ' + (etat === 'suspect' ? 'warn' : s?.modele ? 'ok' : '');
  }

  /* activité récente : vrais événements */
  if ($('#flist')) {
    const ev = events.status === 'fulfilled' ? (Array.isArray(events.value) ? events.value : events.value.evenements || []) : [];
    const list = ev.slice(-8).reverse();
    $('#flist').innerHTML = '';
    list.forEach(e => {
      const li = document.createElement('li');
      const icon = e.level === 'warn' || e.level === 'bad' ? 'i-warn' : e.kind === 'debut' ? 'i-bolt' : 'i-check';
      const cls = e.level === 'warn' || e.level === 'bad' ? 'warn-i' : icon === 'i-check' ? 'ok-i' : 'acc';
      const when = e.t ? new Date(e.t * 1000).toLocaleString('fr-FR', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '';
      li.innerHTML = `<svg class="i ${cls}"><use href="#${icon}"/></svg><div><b></b> <span></span><small>${when}</small></div>`;
      li.querySelector('b').textContent = e.title || e.kind || 'Événement';
      li.querySelector('span').textContent = e.detail || '';
      $('#flist').appendChild(li);
    });
    if (!list.length) $('#flist').innerHTML = '<li><div><b>Rien pour l\'instant</b></div></li>';
  }

  /* bouton pause / reprendre / arrêter */
  $$('#hero [data-dctl]').forEach(b => { b.hidden = !busy; b.disabled = !ctx.control; });
  const bp = $('#q-pause');
  if (bp && st) {
    const paused = PAUSED.has(st.print_status);
    bp.lastElementChild.textContent = paused ? 'Reprendre' : 'Pause'; bp.querySelector('use').setAttribute('href', paused ? '#i-play' : '#i-pause');
    bp.title = paused ? 'Reprendre' : 'Mettre en pause';
    bp.onclick = async () => {
      try {
        await ctl(paused ? '/print/resume' : '/print/pause');
        toast(paused ? 'Impression reprise' : 'Impression mise en pause', 'ok');
      } catch (e) { toast(e.message, 'bad'); }
    };
  }
  const bs = $('#q-stop');
  if (bs) bs.onclick = async () => {
    if (!confirm('Arrêter l\'impression en cours ?')) return;
    try { await ctl('/print/stop'); toast('Impression arrêtée', 'ok'); }
    catch (e) { toast(e.message, 'bad'); }
  };
}

export function startDash() {   // le premier rafraîchissement vient du clic sur l'onglet (pas de requêtes inutiles ailleurs)
  setInterval(() => { if (!document.hidden && !document.getElementById('dash').hidden) refresh(); }, 2500);
  $('#hero-go').onclick = () => document.getElementById('t-lab').click();
  camera();
  init3d();
}
export const refreshDash = () => refresh();

/* une image à la fois, la suivante quand la précédente est affichée ; rien quand l'onglet n'est pas visible */
function camera() {
  const im = $('#cam-img'), msg = $('#cam-msg');
  const next = ms => setTimeout(camera, ms);
  if (document.hidden || document.getElementById('dash').hidden) return void next(700);
  const nx = new Image();
  const guard = setTimeout(() => { nx.onload = nx.onerror = null; next(0); }, 12000);
  nx.onload = () => { clearTimeout(guard); im.src = nx.src; im.hidden = false; msg.hidden = true; next(250); };
  nx.onerror = () => { clearTimeout(guard); im.hidden = true; msg.hidden = false; msg.textContent = 'Caméra indisponible : vérifie que l\'imprimante est allumée et en mode LAN.'; next(5000); };
  nx.src = '/lab/api/camera?t=' + Date.now();
}

/* ---- vue 3D réelle : le modèle associé à l'impression en cours ---- */
let renderer, scene, cam3, model, spinning = !matchMedia('(prefers-reduced-motion: reduce)').matches, loadedFor = null, lvPivot = null, lvFor = '', lvParts = null, lvN = 0, lvBusy = false;
function init3d() {
  const el = $('#view3d'); if (!el || renderer) return;
  renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  el.appendChild(renderer.domElement);
  scene = new THREE.Scene();
  cam3 = new THREE.PerspectiveCamera(38, 1, 0.1, 4000);
  scene.add(new THREE.AmbientLight(0xffffff, 1.1));
  const key = new THREE.DirectionalLight(0xffffff, 2.2); key.position.set(150, 260, 120); scene.add(key);
  const plate = new THREE.Mesh(new THREE.BoxGeometry(256, 4, 256), new THREE.MeshStandardMaterial({ color: 0x23262c, roughness: .85 }));
  plate.position.y = -2; scene.add(plate);
  const grid = new THREE.GridHelper(256, 16, 0x4a505c, 0x31353d); grid.position.y = 0.02; scene.add(grid);
  const fit = () => { const r = el.getBoundingClientRect(); if (!r.width) return; renderer.setSize(r.width, r.height, false); cam3.aspect = r.width / r.height; cam3.updateProjectionMatrix(); };
  fit(); new ResizeObserver(fit).observe(el);
  const loop = () => { requestAnimationFrame(loop); if (document.hidden || document.getElementById('dash').hidden) return; if (spinning) { if (model) model.rotation.y += 0.008; if (lvPivot) lvPivot.rotation.y += 0.008; } renderer.render(scene, cam3); };
  loop();
  const rot = () => $('#v-rot use').setAttribute('href', spinning ? '#i-pause' : '#i-play');
  $('#v-rot').onclick = () => { spinning = !spinning; rot(); }; rot();
  $('#v-fit').onclick = () => fitCam();
}
function fitCam() {   // cadre le modèle ET le plateau, même dans un cadre étroit (téléphone en portrait)
  if (!model || !cam3) return;
  const b = new THREE.Box3().setFromObject(model), c = b.getCenter(new THREE.Vector3());
  const s = Math.max(b.getSize(new THREE.Vector3()).length(), 230) / Math.min(1, cam3.aspect || 1);
  cam3.position.set(c.x + s * .9, c.y + s * .65, c.z + s * 1.05);
  cam3.lookAt(c.x, c.y * .6, c.z);
}
const failed = new Set();   // modèles dont l'aperçu a échoué : on n'insiste pas
let loadKey = null;
const showThumb = url => {
  let im = $('#dthumb');
  if (!im) { im = document.createElement('img'); im.id = 'dthumb'; im.alt = 'Vignette de l\'impression'; $('#dplate').prepend(im); }
  im.hidden = !url; if (url) im.src = url;
  if (renderer) renderer.domElement.style.visibility = url ? 'hidden' : 'visible';
};
async function show3d(m) {
  const g = await new GLTFLoader().loadAsync('/lab/api/models/' + encodeURIComponent(m) + '/preview.glb?v=' + Date.now());
  if (model) scene.remove(model);
  const mesh = g.scene;
  const b = new THREE.Box3().setFromObject(mesh), c = b.getCenter(new THREE.Vector3()), sz = b.getSize(new THREE.Vector3());
  const k = 190 / Math.max(sz.x, sz.y, sz.z, 1);
  mesh.scale.setScalar(k);
  mesh.position.set(-c.x * k, -b.min.y * k, -c.z * k);   // pièce centrée sur le plateau, posée dessus
  model = new THREE.Group(); model.add(mesh);            // le pivot est au centre : la pièce tourne SUR PLACE
  scene.add(model); fitCam(); showThumb(null);
}
/* Ce qui s'imprime vraiment : le modèle source du G-code en cours (sinon sa vignette). Jamais un autre modèle. */
async function loadModelFor(file) {
  if (!scene || loadKey === (file || '')) return;   // inutile de relister la bibliothèque à chaque rafraîchissement
  loadKey = file || '';
  const tag = $('#plate-tag');
  try {
    const models = (await api('/models')) || [];
    if (file) {
      const entry = models.find(x => x.name === file);
      const stem = file.replace(/\.gcode$/i, '');
      const guess = models.map(x => x.name).filter(n => n && !/\.gcode$/i.test(n) && stem.startsWith(n.replace(/\.[^.]+$/, ''))).sort((a, b) => b.length - a.length)[0];
      const src = entry?.source || guess;
      if (src && !failed.has(src)) {
        try { await show3d(src); if (tag) tag.textContent = nice(file); return; } catch { failed.add(src); }
      }
      if (entry || src) {   // pas de 3D possible : la vignette embarquée dans le G-code montre la vraie impression
        showThumb('/lab/api/models/' + encodeURIComponent(entry ? file : src) + '/thumb.png');
        if (tag) tag.textContent = nice(file);
        return;
      }
      if (tag) tag.textContent = nice(file) + ' · aperçu indisponible';
      showThumb(null); return;
    }
    // au repos : le modèle le plus récent de la bibliothèque
    showThumb(null);
    const byDate = models.filter(x => x.mtime && !/\.gcode$/i.test(x.name)).sort((a, b) => b.mtime - a.mtime).map(x => x.name);
    for (const m of byDate.filter(n => !failed.has(n)).slice(0, 3)) {
      try { await show3d(m); if (tag) tag.textContent = nice(m) + ' · dernier modèle'; return; } catch { failed.add(m); }
    }
    if (tag) tag.textContent = '';
  } catch { if (tag) tag.textContent = 'Aperçu 3D indisponible'; loadKey = null; }
}

/* Couche en cours : pendant l'impression, la vue 3D montre le G-code réel, imprimé en couleur, reste en gris (comme l'onglet Imprimante) */
async function layerView(busy, file, cur) {
  if (!scene) return;
  const name = (file || '').split('/').pop();
  if (!busy || !name) {
    if (lvPivot) lvPivot.visible = false;
    if (model) model.visible = true;
    return;
  }
  if (name !== lvFor) {
    if (lvBusy) return;
    lvBusy = true; lvFor = name; lvParts = null;
    let d = null;
    try { d = await api('/models/' + encodeURIComponent(name) + '/paths'); } catch {}   // lancée d'ailleurs : pas dans la bibliothèque
    lvBusy = false;
    if (lvPivot) { scene.remove(lvPivot); lvPivot = null; }
    if (!d || name !== lvFor) return;
    const { group, parts } = buildPaths(d), grey = new THREE.LineBasicMaterial({ color: 0x8a97a8, transparent: true, opacity: .2 });
    parts.forEach(p => {
      const g = new THREE.BufferGeometry(); g.setAttribute('position', p.lines.geometry.getAttribute('position'));
      p.rest = new THREE.LineSegments(g, grey); p.rest.visible = p.lines.visible; group.add(p.rest);
    });
    group.rotation.x = -Math.PI / 2;   // le G-code est Z vers le haut
    lvPivot = new THREE.Group(); lvPivot.add(group); scene.add(lvPivot);
    lvParts = parts; lvN = d.layers.length;
  }
  if (!lvParts || !lvPivot) return;
  lvPivot.visible = true; if (model) model.visible = false;
  const th = $('#dthumb'); if (th) th.hidden = true; if (renderer) renderer.domElement.style.visibility = 'visible';
  const l = Math.max(0, Math.min(lvN, cur || 0));
  lvParts.forEach(p => {
    const done = p.start[l] * 2, all = p.start[lvN] * 2;
    p.lines.geometry.setDrawRange(0, done); p.rest.geometry.setDrawRange(done, all - done);
  });
  const tag = $('#plate-tag'); if (tag) tag.textContent = 'Couche ' + l + ' / ' + lvN;
}
