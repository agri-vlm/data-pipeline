const sum = (list) => list.reduce((a, b) => a + b, 0);
const outcomes = () => OUTCOMES.map((_, i) => sum(CLASSES.map((c) => c.batch[i])));
const PAIRS_TOTAL = sum(outcomes());

// ---------- shared pieces ----------
function card(title, body, extra = '', pad = true) {
  return `<section class="card"><div class="card-h"><h2>${title}</h2><span class="spacer"></span>${extra}</div>${pad ? `<div class="card-b">${body}</div>` : body}</section>`;
}
function head(title, sub, actions = '') {
  return `<div class="head"><div><h1>${title}</h1>${sub ? `<p class="sub">${sub}</p>` : ''}</div>${actions}</div>`;
}
function opt(value, current, label = value) {
  return `<option value="${esc(value)}" ${value === current ? 'selected' : ''}>${esc(label || '(empty)')}</option>`;
}
// Every table. `heads` holds a label, or [label, 'num'] for a column of figures. `rows` is the row markup.
function table(heads, rows, { cls = '', id = '', empty = 'No items match this filter.' } = {}) {
  return `<div class="tbl-wrap"><table class="t ${cls}"><thead><tr>${heads.map((h) => (Array.isArray(h) ? `<th class="${h[1]}">${h[0]}</th>` : `<th>${h}</th>`)).join('')}</tr></thead>
    <tbody ${id ? `id="${id}"` : ''}>${rows || `<tr class="none"><td colspan="${heads.length}">${empty}</td></tr>`}</tbody></table></div>`;
}
// A bar with its figures below it. `parts` is a list of [label, count, colour].
function ratio(parts) {
  return `<span class="res"><span class="bar thin" aria-hidden="true">${parts.map(([label, n, colour]) => (n ? `<span title="${fmt(n)} ${esc(label)}" style="flex:${n};background:var(${colour})"></span>` : '')).join('')}</span>
    <span class="figs">${parts.map(([label, n, colour]) => `<span><i class="sw" style="background:var(${colour})"></i><b>${fmt(n)}</b> ${esc(label)}</span>`).join('')}</span></span>`;
}
// A ring for the parts of one whole, with the total in the middle. `parts` is a list of [label, count, colour].
function donut(parts, unit) {
  const total = sum(parts.map((p) => p[1])), shown = parts.filter((p) => p[1]), gap = shown.length > 1 ? 1.5 : 0;
  let start = 0;
  const arcs = shown.map(([label, n, colour]) => {
    const share = 100 * n / total, arc = `<circle cx="21" cy="21" r="16" pathLength="100" ${gap ? `stroke-dasharray="${Math.max(share - gap, .5)} 100" stroke-dashoffset="${-start}"` : ''} style="stroke:var(${colour})"><title>${esc(label)}: ${fmt(n)} (${pct(n, total)})</title></circle>`;
    start += share;
    return arc;
  }).join('');
  return `<div class="donut"><svg viewBox="0 0 42 42" role="img" aria-label="${esc(shown.map(([label, n]) => `${label} ${pct(n, total, 0)}`).join(', '))}">${arcs}</svg><span><b style="font-size:${Math.min(24, 130 / fmt(total).length)}px">${fmt(total)}</b>${unit}</span></div>`;
}
function progress(done, total, unit, colour) {
  return `<span class="res"><span class="bar thin" aria-hidden="true">${done ? `<span style="flex:${done};background:var(${colour})"></span>` : ''}${total > done ? `<span style="flex:${total - done};background:var(--line)"></span>` : ''}</span>
    <span class="figs"><span><b>${fmt(done)} / ${fmt(total)}</b> ${unit}</span></span></span>`;
}
// The first thing to read on a run or a batch: its state, then its result. The note line keeps its height when empty.
function hero(state, result, note) {
  return `<section class="hero"><div class="hero-state">${state}</div><div class="hero-res">${result}</div><p class="hero-note">${note}</p></section>`;
}
const backTo = (label) => `<div class="back"><button class="linkbtn" data-act="close"><i class="ph ph-arrow-left"></i> ${label}</button></div>`;
const outcomeBar = () => ratio(outcomes().map((n, i) => [OUTCOMES[i][0].toLowerCase(), n, OUTCOMES[i][1]]));
function prio(p) { return `<span class="tag ${p === 'P0' ? 't-bad' : p === 'P1' ? 't-warn' : 't-mute'}">${p}</span>`; }
function stIcon(state) {
  if (state === 'run') return '<span class="st run" aria-label="Running"></span>';
  const ic = { ok: 'ph-check-circle', bad: 'ph-x-circle', wait: 'ph-circle-dashed', cancel: 'ph-prohibit' }[state];
  return `<span class="st ${state}" aria-label="${state}"><i class="ph-fill ${ic}"></i></span>`;
}
// Highlights every match of q; each piece is escaped on its own.
function hl(text, q) {
  if (!q) return esc(text);
  const parts = text.split(new RegExp(`(${q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'ig'));
  return parts.map((p, i) => (i % 2 ? `<mark>${esc(p)}</mark>` : esc(p))).join('');
}
// Wilson score interval, the interval gates 7.6 and 7.8 report.
function wilson(k, n, z = 1.96) {
  if (!n) return [0, 0];
  const p = k / n, d = 1 + (z * z) / n, c = p + (z * z) / (2 * n);
  const m = z * Math.sqrt((p * (1 - p)) / n + (z * z) / (4 * n * n));
  return [Math.max(0, (c - m) / d), Math.min(1, (c + m) / d)];
}
const noData = (text) => `<p class="muted">${text}</p>`;
// For a button whose endpoint does not exist yet.
const NO_API = 'The backend cannot do this yet.';
// Shorten long hex IDs to head…tail; short readable IDs like pair_p0 stay untouched.
const compactId = (id) => String(id ?? '').replace(/[0-9a-f][0-9a-f-]{31,}/g, (hex) => `${hex.slice(0, 8)}…${hex.slice(-4)}`);
function idText(id, label) {
  return `<span title="${esc(id)}">${esc(compactId(id))}</span><button type="button" class="ib copy" data-act="copy_id" data-id="${esc(id)}" aria-label="Copy ${esc(label)}" title="Copy ${esc(label)}"><i class="ph ph-copy"></i></button>`;
}
ACTIONS.copy_id = async (el) => {
  try { await navigator.clipboard.writeText(el.dataset.id); toast('Copied'); }
  catch (_) { toast('Cannot copy. Select the ID and copy it.'); }
};
function isTyping() { return /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName); }
function emptyState(text) {
  return `<div class="card card-b" style="text-align:center;padding:48px 16px"><i class="ph ph-check-circle" style="font-size:32px;color:var(--faint)"></i><p>${text}</p><button class="btn" data-go="queue"><i class="ph ph-tray"></i>Back to queue</button></div>`;
}

// ---------- queue items shared by the review screens ----------
function openItem(k) {
  const want = S.open?.[k];
  return QUEUE.find((q) => q.kind === k && q.id === want) || QUEUE.find((q) => q.kind === k);
}
function openQueueItem(it) {
  if (it.kind === 'label_conflict') {
    if (RELABEL.some((r) => r.id === it.id)) relabelState().sel = it.id;
    go('relabel');
    return;
  }
  S.open = { ...S.open, [it.kind]: it.id };
  go(it.kind);
}
// Moves a pending pair of the batch to accepted or rejected, or back again.
function moveOutcome(id, verdict, by) {
  if (!QA[id]) return;
  const [crop, disease] = QA[id].label.split(', '), { batch } = CLASSES.find((c) => c.crop === crop && c.disease === disease);
  batch[2] -= by;
  batch[verdict === 'REJECTED' ? 3 : 1] += by;
}
// Takes the item off the queue. `entry` replaces parts of the logged change and `revert` undoes what the
// caller changed. With `entry` null the caller logs the change and gets the undo, so one decision has one undo.
function settle(it, verdict, entry = {}, revert) {
  const idx = QUEUE.indexOf(it), decision = { t: now(), id: it.id, kind: it.kind, verdict };
  if (idx < 0) return;
  QUEUE.splice(idx, 1);
  S.open = { ...S.open, [it.kind]: undefined };
  (S.decisions ||= []).unshift(decision);
  moveOutcome(it.id, verdict, 1);
  const undo = () => { QUEUE.splice(idx, 0, it); S.decisions.splice(S.decisions.indexOf(decision), 1); moveOutcome(it.id, verdict, -1); revert?.(); };
  if (!entry) return undo;
  change({ did: 'decided', on: it.id, run: it.run, from: 'In review', to: verdict, why: `Review reason: ${it.why}`, ...entry }, `${it.id}: ${verdict}`, undo);
}
function reviewHead(it, title) {
  const same = QUEUE.filter((q) => q.kind === it.kind);
  return head(title, `${kind(it.kind)} ${prio(it.p)} &nbsp;${esc(it.why)}`,
    `<span class="row"><b>${same.indexOf(it) + 1} / ${same.length}</b>${runRef(it.run)}</span>`);
}
ACTIONS.open = (el) => openQueueItem(QUEUE.find((q) => q.id === el.dataset.id));

// ---------- counts used by the sidebar and the dashboard ----------
function relabelState() { return (S.relabel ||= { sel: null, draft: {}, reason: {}, status: {}, audit: [] }); }
function relabelPending() { const st = relabelState(); return RELABEL.filter((r) => !st.status[r.id]).length; }
function auditState() { return (S.audit ||= { i: 0, res: {}, note: '' }); }
function auditLeft() { return AUDIT.length - Object.keys(auditState().res).length; }
// A gate with nothing to count has not run; an empty count is not a pass.
function gateView(g) {
  if (g.id === '7.1' && PAIRS_TOTAL) {
    const pending = outcomes()[2];
    return { ...g, state: pending ? 'FAIL' : 'PASS', detail: `${pending} of ${PAIRS_TOTAL} pairs pending` };
  }
  if (g.id !== '7.8' || !AUDIT.length) return g;
  const res = Object.values(auditState().res), missed = res.filter((r) => r.v === 'WRONG').length;
  const state = auditLeft() ? 'IN PROGRESS' : missed ? 'FAIL' : 'PASS';
  return { ...g, state, detail: `${res.length} / ${AUDIT.length} pairs graded, ${missed} missed` };
}
// Label conflicts in the queue are the same items as on the Relabel screen, so they count once.
function backlog() {
  const n = (k) => QUEUE.filter((q) => q.kind === k).length;
  return [['quarantine', n('quarantine'), 'quarantine'], ['link_pair', n('link_pair'), 'link_pair'], ['qa_validation', n('qa_validation'), 'qa_validation'],
    ['relabel', relabelPending(), 'relabel'], ['leakage_audit', auditLeft(), 'audit']];
}
