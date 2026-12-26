

const $ = id => document.getElementById(id);
const SLOT = ['#E53935', '#1E88E5', '#43A047', '#FDD835'];
const MESH = ['stl', '3mf', 'obj', 'glb', 'gltf', 'ply'];
const esc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const api = async (p, o) => { const r = await fetch('/lab/api' + p, o); if (r.status === 401) { location.href = '/lab/login.html'; throw new Error('Code d\'accès requis'); } const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.detail || r.statusText); return j; };
/* the printer's state; an error, a printer away or a server that no longer answers is an error, never « Prête » */
const etat = async () => { const r = await fetch('/status', { signal: AbortSignal.timeout?.(12000) }); if (!r.ok) throw new Error(r.statusText); return r.json(); };
const toast = (msg, kind = '') => { const t = document.createElement('div'); t.className = 'toast ' + kind; t.textContent = msg; $('toasts').append(t); setTimeout(() => t.remove(), kind === 'bad' ? 9000 : 5000); };
const shortTime = t => !t ? '–' : t.replace(/(\d+)d\s*/, '$1 j ').replace(/(\d+)h\s*(\d+)m.*/, '$1 h $2').replace(/^(\d+)m\s*\d+s$/, '$1 min');
const size = b => b > 1e9 ? (b / 1e9).toFixed(1).replace('.', ',') + ' Go' : b > 1e6 ? (b / 1e6).toFixed(1) + ' Mo' : Math.max(1, Math.round(b / 1e3)) + ' Ko';

// a file name to read: no generation timestamp, no extension; a G-code keeps its model and layer height
// ("atelier_couleurs_00015_clean_canvas_0.24mm_PLA_Silk_Noel-PLA.gcode" -> "atelier couleurs 00015 clean · 0,24 mm")
const nice = n => {
  const g = /^(.*?)(?:_canvas)?_(\d+(?:\.\d+)?)mm_.*\.gcode$/i.exec(n || '');
  const base = (g ? g[1] : String(n || '').replace(/\.[^.]+$/, '')).replace(/^\d{8}-\d{6}_/, '').replace(/_/g, ' ').trim();
  return (base || n) + (g ? ` · ${g[2].replace('.', ',')} mm` : '');
};
const hooks = {};   // set by other modules (core imports nobody, so it is always ready first)
const ctx = {}, cfg = {};   // filled once at boot (Object.assign: other modules hold these objects)
const spools = {};

const durSec = t => { if (!t) return 0; let s = 0; for (const [, n, u] of t.matchAll(/(\d+)([dhms])/g)) s += +n * { d: 86400, h: 3600, m: 60, s: 1 }[u]; return s; };
const fmtG = g => g >= 1000 ? (g / 1000).toFixed(2).replace('.', ',') + ' kg' : Math.round(g) + ' g';
// a size always names its sides, in this order: across the plate (left to right), front to back, up
const sizeTxt = (s, dec = 0) => { const f = v => (+v).toFixed(dec).replace('.', ','); return `largeur ${f(s[0])} × profondeur ${f(s[1])} × hauteur ${f(s[2])} mm`; };
const euro = e => (e ?? 0).toFixed(2).replace('.', ',') + ' €';
const STATE = { 0: 'Prête', 1: 'Mise en origine', 5: 'Pause…', 6: 'En pause', 7: 'Arrêt…', 8: 'Arrêtée', 9: 'Terminée', 12: 'Reprise', 13: 'Impression', 14: 'Erreur', 15: 'Nivellement', 16: 'Préchauffe', 27: 'Changement de filament' };
const BUSY = new Set([1, 5, 6, 7, 12, 13, 15, 16, 27, 28, 29]);
const ctl = async (path, body) => {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined });
  const j = await r.json().catch(() => ({})); if (!r.ok) throw new Error(j.detail || r.statusText); return j;
};
const SCREEN_ONLY = { '/print/resume': 'Reprise refusée en réseau : reprends depuis l\'écran de l\'imprimante.',
  '/print/temperature': 'Température refusée en réseau : règle-la depuis l\'écran de l\'imprimante.' };
const act = async (btn, path, body, okMsg) => {
  if (btn) btn.disabled = true;
  try { await ctl(path, body); if (okMsg) toast(okMsg, 'ok'); setTimeout(() => hooks.afterAct?.(), 600); }
  catch (e) { toast(SCREEN_ONLY[path] ? `${SCREEN_ONLY[path]} (${e.message})` : e.message, 'bad'); }
  if (btn) btn.disabled = !ctx.control;
};
const dur = s => { if (s == null || s <= 0) return '–'; const t = Math.round(s / 60), h = Math.floor(t / 60), m = t % 60; return h ? `${h} h ${String(m).padStart(2, '0')}` : `${m} min`; };   // whole minutes first: never « 4 h 60 »
/* real durations: OrcaSlicer's estimate times the spread of this workshop's past prints (durees.py) */
const durees = { bas: 0.85, mediane: 1, haut: 1.1, n: 0, silencieux: { bas: 1.4, mediane: 1.7, haut: 2, n: 0, defaut: true } };
const dureesReady = fetch('/lab/api/durees').then(r => r.ok ? r.json() : null).then(d => { if (d) Object.assign(durees, d); }).catch(() => {});
const hm = (ms, now = Date.now()) => {   // « 14 h 05 », « demain 04 h 14 », « samedi 13 h 45 »: a long print ends days later
  const d = new Date(ms), t = d.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' }).replace(':', ' h ');
  const days = Math.round((new Date(d).setHours(0, 0, 0, 0) - new Date(now).setHours(0, 0, 0, 0)) / 86400000);
  return days === 0 ? t : days === 1 ? `demain ${t}` : days < 7 ? `${d.toLocaleDateString('fr-FR', { weekday: 'long' })} ${t}` : `${d.toLocaleDateString('fr-FR', { day: 'numeric', month: 'short' })} ${t}`;
};
const reelTxt = s => s > 0 ? `en pratique ${dur(s * durees.bas)} à ${dur(s * durees.haut)}` : '';
const finTxt = (s, from = Date.now()) => s > 0 ? `lancée maintenant : fin entre ${hm(from + s * durees.bas * 1000)} et ${hm(from + s * durees.haut * 1000)}` : '';
const dureesNote = () => durees.n ? `Fourchette tirée de tes ${durees.n} dernières impressions terminées : 8 sur 10 ont duré entre ${Math.round(durees.bas * 100)} % et ${Math.round(durees.haut * 100)} % de l'estimation, chauffe comprise.`
  : 'Fourchette par défaut (pas encore assez d\'impressions terminées pour la caler sur ton imprimante).';
/* "finish before hh:mm": the latest start, taking the slow end of the range. The next hh:mm first; when even
   a start right now is too late for it (a long print), the first later day it can still make */
const lancerAvant = (s, hhmm, now = Date.now()) => {
  const [h, m] = String(hhmm).split(':').map(Number); if (!(s > 0) || Number.isNaN(h)) return null;
  const cible = new Date(now); cible.setHours(h, m || 0, 0, 0); if (cible.getTime() <= now) cible.setDate(cible.getDate() + 1);
  const proche = cible.getTime(), slow = s * durees.haut * 1000;
  while (cible.getTime() - slow < now) cible.setDate(cible.getDate() + 1);
  return { cible: cible.getTime(), limite: cible.getTime() - slow, trop_tard: cible.getTime() !== proche, proche, fin_tot: now + slow };
};
const evTime = t => { const d = new Date(t * 1000), now = new Date(); return d.toDateString() === now.toDateString() ? d.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString('fr-FR', { day: 'numeric', month: 'short' }) + ' ' + d.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' }); };

export { etat, hooks, nice, $, BUSY, MESH, SCREEN_ONLY, SLOT, STATE, act, api, cfg, ctl, ctx, dur, durSec, durees, dureesNote, dureesReady, esc, finTxt, hm, lancerAvant, reelTxt, euro, evTime, fmtG, shortTime, size, sizeTxt, spools, toast };
