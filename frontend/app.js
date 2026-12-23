// Shell of the prototype: router, fixed sidebar, shared view helpers, toasts.
// Screens live in screens/ and register into SCREENS, ACTIONS and KEYS.

// A screen with `panes` lays out its own panes; the others are placed in a single one.
// A screen that lists runs, batches or groups starts on the list: opened() names the one on screen, close() goes back.
const SCREENS = {};   // route -> { title, parent, panes?, render(), mount?(), unmount?(), opened?(), close?() }
const ACTIONS = {};   // data-act name -> handler(el, event)
const KEYS = {};      // route -> { key: handler }
const S = {};         // per-screen UI state, kept across navigation

// A count may be a function so the sidebar follows the sample data as it changes.
const NAV = [
  { items: [['dashboard', 'Dashboard', 'ph-squares-four', () => (RUNS.some((r) => r.state === 'RUNNING') ? 'run' : '')], ['activity', 'Activity', 'ph-clock-counter-clockwise']] },
  { title: 'Data', items: [['sources', 'Sources', 'ph-database', () => SOURCES.length + addState().queued.length], ['dryrun', 'Dry run', 'ph-flask']] },
  { title: 'Review', items: [['queue', 'Queue', 'ph-tray', () => QUEUE.length], ['relabel', 'Relabel', 'ph-tag', () => relabelPending()], ['group', 'Groups', 'ph-stack']] },
  { title: 'Release', items: [['audit', 'Blind audit', 'ph-eye-slash', () => auditLeft()], ['report', 'Batches', 'ph-rocket-launch'], ['glossary', 'Glossary', 'ph-book-open-text']] }
];
// Review screens opened from the queue keep "Queue" highlighted.
const NAV_PARENT = { link_pair: 'queue', quarantine: 'queue', qa_validation: 'queue', label_conflict: 'relabel', addsource: 'sources', newbatch: 'report' };

const STATE_TAG = {
  PASS: 'ok', SUCCESS: 'ok', HEALTHY: 'ok', ACCEPTED: 'info', 'ACCEPTED · EDITED': 'info', RUNNING: 'info', 'IN PROGRESS': 'info', NEW: 'info',
  PENDING: 'warn', DEGRADED: 'warn', HELD: 'warn', 'NEEDS REVIEW': 'warn', ESCALATE: 'warn', CONFLICT: 'warn', UNKNOWN: 'warn',
  REJECTED: 'bad', FAILED: 'bad', FAIL: 'bad', DOWN: 'bad', BLOCKED: 'bad', 'EMPTY Q/A': 'bad', FLAG: 'bad',
  REPAIR: 'gold', EDITED: 'gold', DRAFT: 'gold', RELABELED: 'info',
  QUEUED: 'mute', CANCELLED: 'mute', 'NOT RUN': 'mute', LOCKED: 'mute', UNSURE: 'mute', TRAIN: 'mute', VAL: 'mute', TEST: 'info', INGESTED: 'ok',
  'SAME LEAF': 'ok', 'DIFFERENT LEAF': 'info', RELEASED: 'ok', READY: 'ok', OK: 'ok', CORRECT: 'ok', WRONG: 'bad'
};
const STATE_ICON = { ok: 'ph-check-circle', info: 'ph-info', warn: 'ph-warning', bad: 'ph-x-circle', gold: 'ph-wrench', mute: 'ph-circle' };
const KIND_ICON = { link_pair: 'ph-link', quarantine: 'ph-lock-simple', qa_validation: 'ph-translate', label_conflict: 'ph-tag', leakage_audit: 'ph-eye-slash', relabel: 'ph-pencil-simple-line', unknown: 'ph-question', human_flag: 'ph-flag' };

// ---------- helpers used by every screen ----------
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function tag(state, icon = true) {
  const intent = STATE_TAG[state] || 'mute';
  return `<span class="tag t-${intent}">${icon ? `<i class="ph-fill ${STATE_ICON[intent]}"></i>` : ''}${esc(state)}</span>`;
}
// A state in a table or a header: a large word, with colour on the icon.
function status(state) {
  const intent = STATE_TAG[state] || 'mute', word = state === 'OK' ? 'OK' : state === 'EMPTY Q/A' ? 'Empty Q/A' : state.charAt(0) + state.slice(1).toLowerCase();
  return `<span class="state t-${intent}">${state === 'RUNNING' ? stIcon('run') : `<i class="ph-fill ${STATE_ICON[intent]}"></i>`}${esc(word)}</span>`;
}
const kindName = (k) => (REVIEW_LABEL[k] ? REVIEW_LABEL[k].replace(/s$/, '') : k.replaceAll('_', ' '));
function kind(k) { return `<span class="kind"><i class="ph ${KIND_ICON[k] || 'ph-dot'}"></i>${esc(kindName(k))}</span>`; }
// An id reads like a Roam page link: icon plus text, no brackets.
function ref(id, go, icon) {
  const ic = icon || (id.startsWith('pair') ? 'ph-chat-text' : id.startsWith('grp') ? 'ph-stack' : id.startsWith('run') ? 'ph-flow-arrow' : 'ph-image');
  return `<button class="ref" ${id.startsWith('grp') ? `data-act="group_open" data-id="${esc(id)}"` : go ? `data-go="${go}"` : ''}><i class="ph ${ic}"></i>${esc(id)}</button>`;
}
// Grey stand-in for a leaf photo; only the match points carry colour.
function leaf(size = 160, opts = {}) {
  const spots = opts.spots !== false ? '<g style="fill:var(--leaf-spot)"><circle cx="44" cy="70" r="7"/><circle cx="74" cy="48" r="5"/><circle cx="70" cy="86" r="6"/></g>' : '';
  const pts = opts.points ? '<g style="fill:var(--leaf-point)">' + [[44, 70], [50, 44], [72, 52], [66, 84], [58, 30], [40, 88], [78, 72]].map(([x, y]) => `<circle cx="${x}" cy="${y}" r="2.6"/>`).join('') + '</g>' : '';
  return `<svg width="${size}" height="${size}" viewBox="0 0 120 120" role="img" aria-label="${esc(opts.alt || 'Leaf image')}"><g transform="${opts.rotate ? `rotate(${opts.rotate} 60 60)` : ''}"><path d="M60 8C28 30 18 62 30 92c8 18 22 22 30 22s22-4 30-22c12-30 2-62-30-84z" style="fill:var(--leaf);stroke:var(--leaf-line)" stroke-width="2"/><path d="M60 14v98M60 40l-18-10M60 58l-22-10M60 76l-20-8M60 40l18-10M60 58l22-10M60 76l20-8" style="stroke:var(--leaf-vein)" stroke-width="1.5" fill="none"/>${spots}</g>${pts}</svg>`;
}
function pct(n, d, digits = 1) { return (n / d * 100).toFixed(digits) + '%'; }
function fmt(n) { return Number(n).toLocaleString('en-US'); }
function now() { return new Date().toTimeString().slice(0, 8); }

// A pane has its title on a vertical rail, a scrolling body and an optional status line.
function pane(title, body, foot = '', cls = '') {
  return `<section class="pane ${cls}" aria-label="${esc(title)}"><div class="rail"><span>${esc(title)}</span></div><div class="pane-main"><div class="pane-scroll">${body}</div>${foot ? `<footer class="pane-foot">${foot}</footer>` : ''}</div></section>`;
}
// A square card: heading, short body that fades out at the bottom, one status line.
function square(title, body, foot = '', attrs = '') {
  const el = attrs ? 'button' : 'section';
  return `<${el} class="sq" ${attrs}><span class="sq-t">${title}</span><span class="sq-b">${body}</span>${foot ? `<span class="sq-f">${foot}</span>` : ''}</${el}>`;
}

function toast(msg, undo) {
  const box = document.getElementById('toasts');
  const el = document.createElement('div');
  el.className = 'toast';
  el.innerHTML = `<span style="flex:1">${esc(msg)}</span>${undo ? '<button class="linkbtn">Undo</button>' : ''}`;
  if (undo) el.querySelector('button').onclick = () => { undo(); el.remove(); render(); };
  box.appendChild(el);
  setTimeout(() => el.remove(), 5000);
}

// Every change goes through record(), so the Activity screen misses none. Entries are only ever added.
function record(entry) { ACTIVITY.unshift({ day: 'This session', t: now(), by: 'reviewer-02', from: '', why: '', ...entry, seq: ACTIVITY.length + 1 }); }
function change(entry, msg, undo) {
  record(entry);
  const { seq } = ACTIVITY[0];
  toast(msg, undo && (() => { undo(); record({ ...entry, did: 'reverted', from: entry.to, to: entry.from, why: `Undoes entry ${seq}.` }); }));
}

// ---------- router ----------
let current = null;
function route() { const r = location.hash.replace(/^#\/?/, '').split('?')[0]; return SCREENS[r] ? r : 'dashboard'; }
function go(r) { location.hash = '#/' + r; }

function renderSide(active, first) {
  const nav = NAV_PARENT[active] || active;
  const groups = NAV.map((g) => `<div class="nav-group">${g.title ? `<div class="nav-title">${g.title}</div>` : ''}${g.items.map(([id, label, icon, count]) => { const n = typeof count === 'function' ? count() : count; return `<a class="nav-i" href="#/${id}" ${id === nav ? 'aria-current="page"' : ''}><i class="ph ${icon}"></i>${label}${n === 'run' ? '<span class="dot" title="Running"></span>' : n ? `<span class="n">${n}</span>` : ''}</a>`; }).join('')}</div>`).join('');
  document.getElementById('side').innerHTML = `
    ${groups}
    <div class="side-foot"><i class="ph ph-user-circle"></i>reviewer-02</div>`;
  // On a narrow window the sidebar is one scrolling row; keep the open screen in sight.
  const side = document.getElementById('side'), here = side.querySelector('[aria-current]');
  if (here && first) side.scrollLeft = here.offsetLeft - 16;
}

// The worst service state stays in the top bar on every screen.
function renderHealth() {
  const n = (state) => SERVICES.filter((s) => s.state === state).length, down = n('DOWN'), slow = n('DEGRADED');
  const text = [down && `${down} down`, slow && `${slow} degraded`].filter(Boolean).join(', ') || 'All healthy', intent = down ? 'bad' : slow ? 'warn' : 'ok';
  document.getElementById('health').innerHTML = `<span class="t-${intent}"><i class="ph-fill ${STATE_ICON[intent]}"></i></span><span class="health-text">${text}</span>`;
}

// Redraws a part of the page without moving the reader: open sections stay open and focus stays put.
function redraw(root, draw) {
  const open = new Set([...root.querySelectorAll('details[open] > summary')].map((el) => el.textContent));
  const active = root.contains(document.activeElement) ? document.activeElement : null;
  const same = active && [...active.attributes].filter((a) => /^data-(act|go|change|input|id|key|kind|step|fork|v)$/.test(a.name)).map((a) => `[${a.name}="${CSS.escape(a.value)}"]`).join('');
  draw();
  root.querySelectorAll('details > summary').forEach((el) => { if (open.has(el.textContent)) el.parentElement.open = true; });
  if (same && !root.contains(document.activeElement)) root.querySelector(same)?.focus({ preventScroll: true });
}

function render() {
  const r = route();
  const screen = SCREENS[r];
  if (current && current !== r && SCREENS[current]?.unmount) SCREENS[current].unmount();
  const first = current !== r;
  current = r;
  renderSide(r, first);
  renderHealth();
  const sep = '<i class="ph ph-caret-right" style="font-size:12px"></i>';
  const nav = NAV_PARENT[r] || r;
  const group = NAV.find((g) => g.items.some(([id]) => id === nav))?.title;
  const opened = screen.opened?.();
  const trail = [group && `<span>${group}</span>`, screen.parent && `<a href="#/${screen.parent[0]}">${screen.parent[1]}</a>`,
    opened && `<button class="linkbtn" data-act="close">${esc(screen.title)}</button>`, `<b>${esc(opened || screen.title)}</b>`].filter(Boolean);
  document.getElementById('crumbs').innerHTML = trail.join(sep);
  const page = document.getElementById('page');
  // A pane keeps its scroll position only while it shows the same thing.
  const paneScrolls = () => [...page.querySelectorAll('.pane')].map((el) => [el.getAttribute('aria-label'), el.querySelector('.pane-scroll')]);
  const scrolled = new Map(paneScrolls().map(([label, el]) => [label, el.scrollTop]));
  const draw = () => {
    page.innerHTML = screen.panes ? screen.render() : pane(screen.title, screen.render());
    if (screen.mount) screen.mount(page, first);
  };
  if (first) draw(); else redraw(page, draw);
  if (!first) paneScrolls().forEach(([label, el]) => { el.scrollTop = scrolled.get(label) || 0; });
  if (first) { document.title = screen.title + ' · review console'; }
}

// ---------- events ----------
function paintTheme() {
  const dark = document.documentElement.dataset.theme === 'dark', btn = document.getElementById('theme');
  btn.setAttribute('aria-pressed', dark);
  btn.title = dark ? 'Switch to light' : 'Switch to dark';
  btn.firstElementChild.className = `ph ${dark ? 'ph-sun' : 'ph-moon'}`;
}
document.getElementById('theme').addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('theme', next); } catch (_) { /* the choice lasts until reload */ }
  paintTheme();
});
systemDark.addEventListener('change', () => { applyTheme(); paintTheme(); });
paintTheme();
document.getElementById('back').addEventListener('click', () => history.back());
document.getElementById('forward').addEventListener('click', () => history.forward());
ACTIONS.close = () => SCREENS[route()].close();
document.addEventListener('click', (e) => {
  // A click in the menu always starts at the list, also when the screen is already open.
  const menu = e.target.closest('.nav-i')?.hash.slice(2);
  if (menu) { SCREENS[menu].close?.(); if (menu === route()) render(); return; }
  const g = e.target.closest('[data-go]');
  if (g) { e.preventDefault(); go(g.dataset.go); return; }
  const a = e.target.closest('[data-act]');
  if (a && ACTIONS[a.dataset.act]) { e.preventDefault(); ACTIONS[a.dataset.act](a, e); render(); }
});
document.addEventListener('change', (e) => {
  const a = e.target.closest('[data-change]');
  if (a && ACTIONS[a.dataset.change]) { ACTIONS[a.dataset.change](a, e); render(); }
});
document.addEventListener('input', (e) => {
  const a = e.target.closest('[data-input]');
  if (!a || !ACTIONS[a.dataset.input]) return;
  const pos = a.selectionStart;
  ACTIONS[a.dataset.input](a, e);
  if (a.dataset.live === undefined) return;
  render();
  // Re-rendering replaces the input; give focus and caret back.
  const again = document.querySelector(`[data-input="${a.dataset.input}"]${a.dataset.key ? `[data-key="${a.dataset.key}"]` : ''}`);
  if (again) { again.focus(); try { again.setSelectionRange(pos, pos); } catch (_) {} }
});
document.addEventListener('submit', (e) => {
  const f = e.target.closest('[data-submit]');
  if (f && ACTIONS[f.dataset.submit]) { e.preventDefault(); ACTIONS[f.dataset.submit](f, e); render(); }
});
document.addEventListener('keydown', (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); document.getElementById('find').focus(); return; }
  const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName);
  if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
  const h = KEYS[route()]?.[e.key.toLowerCase()];
  if (h) { e.preventDefault(); h(e); render(); }
});
document.getElementById('find').addEventListener('keydown', (e) => {
  if (e.key !== 'Enter') return;
  const q = e.target.value.trim().toLowerCase();
  const hitQ = QUEUE.find((x) => x.id.toLowerCase().includes(q));
  const hitR = RELABEL.find((x) => x.id === q);
  if (q.startsWith('run')) { if (RUNS.some((r) => r.id === q)) runsState().sel = q; go('dashboard'); }
  else if (q.startsWith('grp')) { SCREENS.group.close(); if (q === GROUP.id) S.group = q; go('group'); }
  else if (hitR) { relabelState().sel = hitR.id; go('relabel'); }
  else if (hitQ) go(hitQ.kind);
  else toast(`No match for “${e.target.value}”`);
  e.target.value = '';
  e.target.blur();
  render();   // the match can be on the screen that is already open
});
window.addEventListener('hashchange', render);
