/* Onglet Imprimante : les cartes se déplacent par glisser-déposer (par l'en-tête), même d'une colonne à l'autre. L'ordre est mémorisé. */
(() => {
  const pv = document.querySelector('#pv .pv');
  if (!pv) return;
  const KEY = 'pv-order-v1';
  const cols = [...pv.querySelectorAll('.col')];
  const cardsOf = c => [...c.children].filter(x => x.classList.contains('card'));
  const all = () => cols.flatMap(cardsOf);
  all().forEach(c => { c.dataset.card = c.id || (c.querySelector('.card-h h3')?.textContent || 'c').trim().toLowerCase().replace(/\W+/g, '-'); });
  const wide = () => matchMedia('(min-width: 981px)').matches;

  try {
    const saved = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (saved && saved.length === cols.length) saved.forEach((ids, i) => ids.forEach(id => {
      const c = pv.querySelector('[data-card="' + CSS.escape(id) + '"]'); if (c) cols[i].appendChild(c);
    }));
  } catch (e) {}
  const save = () => { reset.hidden = false; localStorage.setItem(KEY, JSON.stringify(cols.map(c => cardsOf(c).map(x => x.dataset.card)))); };
  const clear = () => pv.querySelectorAll('.drop-target').forEach(x => x.classList.remove('drop-target'));

  let drag = null;
  all().forEach(c => {
    const h = c.querySelector('.card-h');
    if (h) { h.style.cursor = 'grab'; h.addEventListener('mousedown', e => { if (wide() && !e.target.closest('button, a, input, label, select')) c.draggable = true; }); }
    c.addEventListener('mouseup', () => { c.draggable = false; });
    c.addEventListener('dragstart', e => { drag = c; c.classList.add('dragging'); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', c.dataset.card); });
    c.addEventListener('dragend', () => { c.classList.remove('dragging'); c.draggable = false; clear(); drag = null; save(); });
    c.addEventListener('dragover', e => {
      if (!drag || drag === c) return;
      e.preventDefault(); e.stopPropagation(); clear(); c.classList.add('drop-target');
    });
    c.addEventListener('drop', e => {
      if (!drag || drag === c) return;
      e.preventDefault(); e.stopPropagation();
      const same = drag.parentNode === c.parentNode, kids = [...c.parentNode.children];
      if (same && kids.indexOf(drag) < kids.indexOf(c)) c.after(drag); else c.before(drag);
      clear();
    });
  });
  // déposer dans l'espace libre d'une colonne : la carte passe en bas de cette colonne
  cols.forEach(col => {
    col.addEventListener('dragover', e => { if (drag) { e.preventDefault(); } });
    col.addEventListener('drop', e => { if (drag) { e.preventDefault(); col.appendChild(drag); clear(); } });
  });
  const reset = document.createElement('button');
  reset.className = 'btn ghost'; reset.textContent = '↺ Cartes'; reset.title = 'Remettre les cartes en place';
  reset.style.cssText = 'position:fixed;right:14px;bottom:14px;z-index:5;opacity:.55;font-size:12px';
  reset.onclick = () => { localStorage.removeItem(KEY); location.reload(); };
  reset.hidden = !localStorage.getItem(KEY);   // only once something was moved
  pv.appendChild(reset);
})();
