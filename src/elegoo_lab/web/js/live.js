import { $, BUSY, dur, hm, nice } from './core.js';

/* The loaded spools give the interface its only colour: the ribbon at the top of the page, the discs in the header,
   and --fil, the filament printing right now, which paints every progress bar. All of it read from the CANVAS. */
const HEX = /^#[0-9A-Fa-f]{6}$/;
let trays = [], active = -1, busyNow = false, asked = 0;

const rgb = h => [1, 3, 5].map(i => parseInt(h.slice(i, i + 2), 16));
const lum = c => { const [r, g, b] = c.map(v => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
/* a black spool on the black theme, a white one on the light theme: moved until it reads against the page */
function readable(hex) {
  const bg = getComputedStyle(document.documentElement).getPropertyValue('--surface').trim();
  let c = rgb(hex); if (!HEX.test(bg)) return hex;
  const lb = lum(rgb(bg)), to = lb < .3 ? 255 : 0;
  const ratio = () => { const l = lum(c); return (Math.max(l, lb) + .05) / (Math.min(l, lb) + .05); };
  for (let i = 0; i < 20 && ratio() < 3; i++) c = c.map(v => Math.round(v + (to - v) * .12));
  return `rgb(${c.join(',')})`;
}
const norm = (t, pos) => { const col = String(t.filament_color || t.color || ''), on = +t.status === 1 || +t.status === 2;
  return { pos, id: t.tray_id ?? pos, on, colour: HEX.test(col) ? col : '#888888', type: t.filament_type || t.type || '', name: t.filament_name || '' }; };

export const liveTrays = () => ({ trays, active });
export function paintLive() {
  const cells = [...$('ribbon').children], discs = [...$('live-sp').children];
  trays.slice(0, 4).forEach((t, i) => {
    const now = busyNow && t.on && t.id === active;
    cells[i].style.background = t.on ? t.colour : 'transparent'; cells[i].className = now ? 'now' : '';
    discs[i].style.background = t.on ? t.colour : 'transparent'; discs[i].className = (t.on ? '' : 'off') + (now ? ' now' : '');
    discs[i].title = `Bobine ${i + 1} · ${t.on ? t.name || t.type : 'vide'}`;
  });
  $('ribbon').classList.toggle('on', trays.some(t => t.on)); $('live-sp').hidden = !trays.length;
  const t = busyNow && trays.find(x => x.on && x.id === active);
  if (t) document.documentElement.style.setProperty('--fil', readable(t.colour)); else document.documentElement.style.removeProperty('--fil');
}
export async function liveSpools(force) {
  if (!force && Date.now() - asked < 12000) return;
  asked = Date.now();
  try {
    const c = (await (await fetch('/canvas')).json()).canvas_info || {};
    trays = ((c.canvas_list || [])[0]?.tray_list || []).map(norm); active = c.active_tray_id ?? -1;
  } catch { trays = []; }
  paintLive();
}
export const timeLeft = s => { const i = s?.raw?.PrintInfo || {}; return s?.raw?._cc2?.remaining_time_sec ?? ((i.TotalTicks || 0) - (i.CurrentTicks || 0)); };
/* the strip in the header, the same on every tab */
export function liveStrip(s) {
  const busy = !!s && BUSY.has(s.print_status ?? 0), left = busy ? timeLeft(s) : 0;
  if (busy !== busyNow) { busyNow = busy; paintLive(); }
  $('live-bar').hidden = !busy; $('live-bar').firstElementChild.style.width = (s?.progress || 0) + '%';
  $('live-left').textContent = left > 0 ? `reste ${dur(left)}` : '';
  $('live').title = busy && s.filename ? `${nice(s.filename)}${left > 0 ? ` · fin ${hm(Date.now() + left * 1000)}` : ''}` : 'Suivre l\'impression';
  liveSpools(false);
}
$('live').onclick = () => $('t-ui').click();
addEventListener('cc2-theme', paintLive);
