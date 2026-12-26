/* Tableau de bord : les cartes se déplacent par glisser-déposer (par l'en-tête), l'ordre est mémorisé. */
(() => {
  const dash = document.getElementById('dash');
  if (!dash) return;
  const KEY = 'dash-order-v2';
  const groups = [dash.querySelector('.kpis'), dash.querySelector('.grid')].filter(Boolean);
  const cards = g => [...g.children].filter(c => c.classList.contains('card'));
  const idOf = (c, i) => c.dataset.card || (c.dataset.card = (c.className.match(/\b(kpi|view3d|dcam|queue|feed)\b/g) || ['c']).join('-') + '-' + i);
  groups.forEach(g => cards(g).forEach((c, i) => idOf(c, i)));

  // rétablir l'ordre enregistré
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) || '{}');
    groups.forEach((g, gi) => (saved[gi] || []).forEach(id => {
      const c = g.querySelector('[data-card="' + id + '"]'); if (c) g.appendChild(c);
    }));
  } catch (e) {}
  const save = () => { reset.hidden = false; return localStorage.setItem(KEY, JSON.stringify(groups.map(g => cards(g).map(c => c.dataset.card)))); };

  let drag = null;
  groups.forEach(g => {
    cards(g).forEach(c => {
      const h = c.querySelector('.card-h, .kpi-h') || c;
      h.style.cursor = 'grab';
      h.title = h.title || 'Glisser pour déplacer';
      h.addEventListener('mousedown', e => { if (!e.target.closest('button, ul')) c.draggable = true; });
      c.addEventListener('mouseup', () => { c.draggable = false; });
      c.addEventListener('dragstart', e => {
        drag = c; c.classList.add('dragging');
        e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', c.dataset.card);
      });
      c.addEventListener('dragend', () => { c.classList.remove('dragging'); c.draggable = false; dash.querySelectorAll('.drop-target').forEach(x => x.classList.remove('drop-target')); drag = null; save(); });
      c.addEventListener('dragover', e => {
        if (!drag || drag === c || drag.parentNode !== c.parentNode) return;
        e.preventDefault(); e.dataTransfer.dropEffect = 'move';
        dash.querySelectorAll('.drop-target').forEach(x => x.classList.remove('drop-target'));
        c.classList.add('drop-target');
      });
      c.addEventListener('drop', e => {
        if (!drag || drag === c || drag.parentNode !== c.parentNode) return;
        e.preventDefault();
        const p = c.parentNode, kids = [...p.children];
        if (kids.indexOf(drag) < kids.indexOf(c)) c.after(drag); else c.before(drag);
        c.classList.remove('drop-target');
      });
    });
  });
  const reset = document.createElement('button');
  reset.className = 'mini'; reset.textContent = '↺'; reset.title = 'Remettre les cartes en place';
  reset.style.cssText = 'position:fixed;right:14px;bottom:14px;z-index:5;opacity:.5';
  reset.onclick = () => { localStorage.removeItem(KEY); location.reload(); };
  reset.hidden = !localStorage.getItem(KEY);   // only once something was moved
  dash.appendChild(reset);
})();
