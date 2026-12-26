import { startAlerts } from './alerts.js';
import { $, BUSY, api, cfg, ctx, esc, toast } from './core.js';
import { loadGallery, openBilanById } from './gallery.js';
import { grid, loadFiles, phone, plateMat, renderAdvanced, renderUsages, setUsage } from './lab.js';
import { closeCamera, openPrinter, pollPrinter } from './printer.js';
import { openStart } from './setup.js';
import './fabriquer.js';
import { refreshDash, startDash } from './dash.js';

/* theme */
const mqLight = matchMedia('(prefers-color-scheme: light)');
const resolveTheme = t => t === 'auto' ? (mqLight.matches ? 'sable' : 'noir') : t;
function applyTheme(t) {
  document.documentElement.dataset.theme = resolveTheme(t);
  document.querySelectorAll('[data-theme-pick]').forEach(b => b.classList.toggle('on', b.dataset.themePick === t));
  try { localStorage.setItem('cc2-theme', t); } catch {}
  document.querySelector('meta[name=theme-color]')?.setAttribute('content', getComputedStyle(document.documentElement).getPropertyValue('--bg').trim());   // phone status bar
  dispatchEvent(new Event('cc2-theme'));
  if (plateMat) { const v = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim(); if (!plateMat.map) plateMat.color.set(v('--plate')); grid.material.color.set(v('--grid')); }   // the PEI plate keeps its own look
}
const THEMES = [...document.querySelectorAll('[data-theme-pick]')].map(b => b.dataset.themePick);
const narrow = () => matchMedia('(max-width: 600px)').matches;
// on a phone only the current swatch shows: tapping it moves to the next theme
document.querySelectorAll('[data-theme-pick]').forEach(b => b.onclick = () =>
  applyTheme(narrow() && b.classList.contains('on') ? THEMES[(THEMES.indexOf(b.dataset.themePick) + 1) % THEMES.length] : b.dataset.themePick));
const onSchemeChange = () => { try { if ((localStorage.getItem('cc2-theme') || 'noir') === 'auto') applyTheme('auto'); } catch {} };
if (mqLight.addEventListener) mqLight.addEventListener('change', onSchemeChange); else mqLight.addListener(onSchemeChange);

/* phone: the workshop's three views (Bibliothèque / Aperçu / Préparer) sit in the header instead of a row of their own */
document.querySelector('header .page-title').after($('mnav'));
/* « Plus » (phone and tablet): the display settings, language and help open as a sheet */
function setMore(open) {
  $('side-foot').classList.toggle('open', open); $('more-open').setAttribute('aria-expanded', open);
}
$('more-open').onclick = e => { e.stopPropagation(); setMore(!$('side-foot').classList.contains('open')); };
document.addEventListener('click', e => { if (!e.target.closest('#side-foot')) setMore(false); });

/* tabs & dialogs */
const TABS = ['dash', 'lab', 'ui', 'gal', 'start'];
const SECTION = { dash: 'dash', lab: 'lab', ui: 'pv', gal: 'gal', start: 'start' };
for (const t of TABS) $('t-' + t).onclick = () => {
  TABS.forEach(x => { $('t-' + x).setAttribute('aria-current', x === t ? 'page' : 'false'); $(SECTION[x]).hidden = x !== t; $('t-' + x).classList.toggle('on', x === t); });
  $('page-title').textContent = $('t-' + t).textContent.trim();
  document.body.dataset.tab = t; setMore(false);
  if (t === 'start') openStart();
  if (t === 'gal') loadGallery();
  if (t === 'dash') refreshDash();
  try { localStorage.setItem('cc2-tab', t); } catch {}
  if (t === 'ui') openPrinter(); else closeCamera();
};
document.querySelectorAll('[data-close]').forEach(b => b.onclick = () => b.closest('dialog').close());
$('help-open').onclick = () => $('help').showModal();

/* boot */
if ('serviceWorker' in navigator && isSecureContext) navigator.serviceWorker.register('sw.js', { scope: '/lab/' }).catch(() => {});
let savedTheme = 'noir'; try { savedTheme = localStorage.getItem('cc2-theme') || 'noir'; } catch {}
applyTheme(savedTheme);
Object.assign(ctx, await api('/context'));
$('phone-open').hidden = !ctx.lan || !ctx.local;   // the guide is for the PC: on the phone it's already done
startAlerts();
$('phone-open').onclick = async () => {
  const ph = await api('/phone');
  $('phone-qr').innerHTML = ph.qr; $('phone-url').textContent = ph.url; $('board-url').textContent = ph.url.replace(/\/lab\/$/, '/lab/tableau.html');
  $('ph-ca').hidden = !ph.https; $('ph-n2').textContent = ph.https ? '2' : '1';
  $('ph-net').innerHTML = ph.tailscale
    ? `Avec l'appli <b>Tailscale</b> active sur le téléphone (même compte que ce PC), l'atelier marche partout : chez toi comme dehors. Déjà installée avec l'ancienne adresse ? Réinstalle-la avec celle-ci. Sans Tailscale, à la maison : <code>${esc(ph.local_url)}</code>`
    : 'Le téléphone doit être sur le même Wi-Fi que ce PC.';
  if (ph.https) { $('ph-ca-qr').innerHTML = ph.ca_qr; $('ph-ca-url').textContent = ph.ca_url; }
  $('phone').showModal();
};
document.querySelectorAll('#ph-os button').forEach(b => b.onclick = () => {
  document.querySelectorAll('#ph-os button').forEach(x => x.classList.toggle('on', x === b));
  document.querySelectorAll('#phone .ph-os').forEach(p => p.hidden = !p.classList.contains(b.dataset.os));
});
if (/iPhone|iPad/.test(navigator.userAgent)) document.querySelector('#ph-os [data-os="ios"]').click();
else if (/CrOS/.test(navigator.userAgent)) document.querySelector('#ph-os [data-os="chromeos"]').click();
/* install button (Android / Chrome offer it once the app is installable) */
let installEv = null;
addEventListener('beforeinstallprompt', e => {
  e.preventDefault(); installEv = e; $('install').hidden = false;
  if (matchMedia('(max-width: 860px)').matches) toast('Tu peux installer l\'atelier comme une appli : bouton « Installer l\'appli » en haut.');
});
addEventListener('appinstalled', () => { $('install').hidden = true; toast('Appli installée : retrouve « Atelier CC2 » sur l\'écran d\'accueil.', 'ok'); });
$('install').onclick = async () => { if (!installEv) return; installEv.prompt(); await installEv.userChoice; installEv = null; $('install').hidden = true; };
Object.assign(cfg, await api('/slicer').catch(() => ({ available: false })));
if (cfg.available) { $('quality').innerHTML = cfg.qualities.map(q => `<option ${q === cfg.default_quality ? 'selected' : ''}>${esc(q)}</option>`).join(''); renderAdvanced(); renderUsages(); setUsage('decoratif'); }
else { $('go').disabled = true; $('go').title = cfg.error || 'Slicer indisponible'; }
loadFiles(); pollPrinter(); startDash();
if (!narrow()) api('/comfy').then(c => { $('ai-open').hidden = !c.online; }).catch(() => {});   // the ComfyUI generator only shows when there is one
// on a phone the printer comes first (and the first-day guide is for the PC)
let t0 = 'dash'; try { t0 = location.hash === '#imprimante' ? 'ui' : localStorage.getItem('cc2-tab') || 'dash'; } catch {}
if (narrow() && t0 === 'start') t0 = 'ui';
if (!TABS.includes(t0)) t0 = 'dash';
$('t-' + t0).click();

/* a link from the phone notification (ntfy « Faire le bilan ») opens that print's review */
function bilanFromHash() {   // also when the workshop is already open in that tab: only the hash changes
  const m = /^#bilan=(.+)$/.exec(location.hash);
  if (m) { history.replaceState(null, '', location.pathname); openBilanById(decodeURIComponent(m[1])); }
}
bilanFromHash(); addEventListener('hashchange', bilanFromHash);

/* phone: a print in progress opens straight on the follow-up view */
if (narrow()) fetch('/status').then(r => r.json()).then(s => { if (BUSY.has(s.print_status ?? 0) && $('pv').hidden) $('t-ui').click(); }).catch(() => {});

/* rarely used cards fold under their title (on a phone; the printer's files and history everywhere): tap the title */
/* the printer's settings cards (camera watch, machine, upkeep, terminal) fold everywhere: the print first.
   Each card remembers whether it was left open. */
const foldKey = c => 'cc2-open-' + (c.querySelector('.card-h h3')?.textContent || '').trim();
document.querySelectorAll('#pv .card.o2, #pv .card.late').forEach(c => {
  c.classList.add('fold');
  try { if (c.classList.contains('fold-all') && localStorage.getItem(foldKey(c)) === '1') c.classList.add('open'); } catch {}
  c.querySelector('.card-h').addEventListener('click', e => {
    if (!(narrow() || c.classList.contains('fold-all')) || e.target.closest('a, button, input, label, select')) return;
    c.classList.toggle('open');
    try { localStorage.setItem(foldKey(c), c.classList.contains('open') ? '1' : '0'); } catch {}
  });
});


export { applyTheme, installEv, savedTheme };


/* the preparation panel shows purpose, height and supports; the rest sits under "Plus d'options" (every screen size) */
['split', 'split-note', 'plate', 'pauses', 'copies', 'quality', 'infill', 'adv', 'mode-box'].forEach(id => {
  const el = $(id); (el?.closest('.field, .switch, details') || el)?.classList.add('m-more');
});
document.querySelector('#prep .xform')?.classList.add('m-more'); $('orient')?.closest('.switch')?.classList.add('m-more');   // mirror, scale, auto orientation: rarely needed
$('m-more').onclick = () => {
  const sect = $('m-more').closest('.sect'); sect.classList.toggle('m-open');
  $('m-more').textContent = sect.classList.contains('m-open') ? 'Moins d\'options' : 'Plus d\'options';
};

/* long help paragraphs: two lines, « Lire la suite » unfolds them (warnings and live messages stay whole) */
const LONG_NOTE = 110;
document.querySelectorAll('p.note').forEach(p => {
  const live = p.id && !['chat-note', 'opt-hint'].includes(p.id);
  if (live || p.closest('#result, #opt-res, #advice') || p.textContent.length < LONG_NOTE || /⚠/.test(p.textContent)) return;
  p.classList.add('clamp');
  const more = document.createElement('button');
  more.type = 'button'; more.className = 'note-more'; more.textContent = 'Lire la suite';
  more.onclick = () => { const open = p.classList.toggle('open'); more.textContent = open ? 'Réduire' : 'Lire la suite'; };
  p.after(more);
});

/* the preparation panel's steps: a tap scrolls to the step, scrolling lights the step in view */
{
  const panel = document.querySelector('#lab > .panel'), bar = $('steps'), secs = { c: 'st-c', r: 'st-r', i: 'st-i' };
  const top = id => $(id).getBoundingClientRect().top - panel.getBoundingClientRect().top - bar.offsetHeight;
  bar.querySelectorAll('button').forEach(b => b.onclick = () =>
    panel.scrollTo({ top: panel.scrollTop + top(secs[b.dataset.step]), behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' }));
  const mark = () => {
    const end = panel.scrollTop + panel.clientHeight >= panel.scrollHeight - 4;
    const cur = end && panel.scrollTop > 0 ? 'i' : top('st-i') < 60 ? 'i' : top('st-r') < 60 ? 'r' : 'c';
    bar.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.step === cur));
  };
  panel.addEventListener('scroll', mark, { passive: true });
}
