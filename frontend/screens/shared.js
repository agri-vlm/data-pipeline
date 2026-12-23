const OUTCOMES = [['PASS', 741, '--s-pass'], ['ACCEPTED', 30, '--s-accepted'], ['PENDING', 9, '--s-pending'], ['REJECTED', 32, '--s-rejected']];
const PAIRS_TOTAL = OUTCOMES.reduce((sum, o) => sum + o[1], 0);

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
function settle(it, verdict) {
  const idx = QUEUE.indexOf(it);
  if (idx < 0) return;
  QUEUE.splice(idx, 1);
  S.open = { ...S.open, [it.kind]: undefined };
  (S.decisions ||= []).unshift({ t: now(), id: it.id, kind: it.kind, verdict });
  toast(`${it.id}: ${verdict}`, () => { QUEUE.splice(idx, 0, it); S.decisions.shift(); });
}
function reviewHead(it, title) {
  const same = QUEUE.filter((q) => q.kind === it.kind);
  return head(title, `${kind(it.kind)} ${prio(it.p)} &nbsp;${esc(it.why)}`,
    `<span class="muted small">${same.indexOf(it) + 1} of ${same.length} · ${runRef(it.run)}</span>`);
}
ACTIONS.open = (el) => openQueueItem(QUEUE.find((q) => q.id === el.dataset.id));

// ---------- counts used by the sidebar and the dashboard ----------
function relabelState() { return (S.relabel ||= { sel: RELABEL[0].id, draft: {}, reason: {}, status: {}, audit: [] }); }
function relabelPending() { const st = relabelState(); return RELABEL.filter((r) => !st.status[r.id]).length; }
function auditState() { return (S.audit ||= { i: 0, res: {}, note: '' }); }
function auditLeft() { return AUDIT.length - Object.keys(auditState().res).length; }
function gateView(g) {
  if (g.id !== '7.8') return g;
  const res = Object.values(auditState().res), missed = res.filter((r) => r.v === 'WRONG').length;
  const state = auditLeft() ? 'IN PROGRESS' : missed ? 'FAIL' : 'PASS';
  return { ...g, state, detail: `Blind audit ${res.length} / ${AUDIT.length} · ${missed} missed` };
}
function backlog() {
  const n = (k) => QUEUE.filter((q) => q.kind === k).length;
  return [['quarantine', n('quarantine'), 'quarantine'], ['link_pair', n('link_pair'), 'link_pair'], ['qa_validation', n('qa_validation'), 'qa_validation'],
    ['label_conflict', n('label_conflict'), 'relabel'], ['relabel', relabelPending(), 'relabel'], ['leakage_audit', auditLeft(), 'audit']];
}
