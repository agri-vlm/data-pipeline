// ================= Queue =================
function queueState() { return (S.q ||= { kind: '', p: '', run: '' }); }
ACTIONS.q_kind = (el) => { queueState().kind = el.dataset.id; };
ACTIONS.q_p = (el) => { queueState().p = el.value; };
ACTIONS.q_run = (el) => { queueState().run = el.value; };
function queueRows() {
  const st = queueState();
  return QUEUE.filter((q) => (!st.kind || q.kind === st.kind) && (!st.p || q.p === st.p) && (!st.run || q.run === st.run))
    .sort((a, b) => a.p.localeCompare(b.p) || b.age - a.age);
}
function openNext() { const first = queueRows()[0]; if (first) openQueueItem(first); else toast('No items match this filter'); }
ACTIONS.q_next = openNext;
KEYS.queue = { n: openNext };

// What the reviewer will judge: the Vietnamese answer, or the photos.
function queuePreview(q) {
  if (QA[q.id]) return `<span class="quote">${esc(QA[q.id].aVi)}</span>`;
  return `<span class="sq-pics">${q.id.split(' ↔ ').map((id, i) => leaf(76, { rotate: i * 12, alt: id })).join('')}</span>`;
}

SCREENS.queue = {
  title: 'Queue',
  render() {
    const st = queueState(), rows = queueRows();
    const kinds = ['', 'quarantine', 'link_pair', 'qa_validation', 'label_conflict'];
    return `
      ${head('Queue', 'Highest priority first',
        '<button class="btn primary" data-act="q_next"><i class="ph ph-arrow-right"></i>Next<span class="kbd">N</span></button>')}
      <div class="row">
        <div class="chips">${kinds.map((k) => `<button class="chip" data-act="q_kind" data-id="${k}" aria-pressed="${st.kind === k}">${k ? `<i class="ph ${KIND_ICON[k]}"></i>${REVIEW_LABEL[k]}` : 'All'}<span class="n">${QUEUE.filter((q) => (!k || q.kind === k) && (!st.run || q.run === st.run)).length}</span></button>`).join('')}</div>
        <span class="spacer"></span>
        <label class="row small muted">Run<select class="input" data-change="q_run">${['', ...new Set(QUEUE.map((q) => q.run))].map((r) => opt(r, st.run, r || 'All')).join('')}</select></label>
        <label class="row small muted">Priority<select class="input" data-change="q_p">${['', 'P0', 'P1', 'P2'].map((p) => opt(p, st.p, p || 'All')).join('')}</select></label>
      </div>
      ${rows.length ? `<div class="sqs">${rows.map((q) => square(esc(q.id), `
        <span class="reason">${esc(q.why)}</span><dl class="props"><dt>Type</dt><dd>${kindName(q.kind)}</dd><dt>Run</dt><dd>${q.run}</dd></dl>${queuePreview(q)}`,
        `<span class="${q.p === 'P0' ? 'urgent' : ''}">${q.p}</span><span class="spacer"></span>${q.age} h in queue`,
        `data-act="open" data-id="${esc(q.id)}"`)).join('')}</div>` : '<p class="muted">No items match this filter.</p>'}
      ${S.decisions?.length ? card('Recent decisions', `<div class="timeline">${S.decisions.slice(0, 6).map((d) => `<div class="ev"><i class="ph ph-check"></i><span><b>${esc(d.id)}</b> ${tag(d.verdict)}<div class="small muted">${d.t}, reviewer-02</div></span></div>`).join('')}</div>`) : ''}`;
  }
};

// ================= Image pair (link_pair) =================
function decideLink(verdict) { const it = openItem('link_pair'); if (it) settle(it, verdict); }
ACTIONS.lp = (el) => decideLink(el.dataset.v);
ACTIONS.lp_pts = () => { S.lpHidePts = !S.lpHidePts; };
KEYS.link_pair = { 1: () => decideLink('SAME LEAF'), 2: () => decideLink('DIFFERENT LEAF'), 3: () => decideLink('UNSURE') };

SCREENS.link_pair = {
  title: 'Image pair', parent: ['queue', 'Queue'],
  render() {
    const it = openItem('link_pair');
    if (!it) return head('Image pair') + emptyState('No image pairs to review');
    const [a, b] = it.id.split(' ↔ ');
    const sp = it.why.match(/TRAIN|VAL|TEST/g) || [];
    const sa = sp[0], sb = sp[1] || sp[0];
    const m = (it.why.match(/(\d+) matches/) || [])[1];
    const pic = (id, split, rot) => `<figure style="margin:0;display:flex;flex-direction:column;gap:8px"><div class="pic" style="height:300px">${leaf(240, { points: !S.lpHidePts, rotate: rot, alt: id })}</div><figcaption class="row">${ref(id)}${tag(split)}</figcaption></figure>`;
    return `
      ${reviewHead(it, 'Same leaf?')}
      <div class="cols">
        <div class="wide">${card('Compare', `<div class="grid g2">${pic(a, sa, 0)}${pic(b, sb, 12)}</div>`,
          `<button class="btn sm" data-act="lp_pts" aria-pressed="${!S.lpHidePts}"><i class="ph ph-${S.lpHidePts ? 'eye-slash' : 'eye'}"></i>Matching points</button>`)}</div>
        <div class="narrow">${card('Evidence', `<dl class="kv" style="grid-template-columns:100px 1fr">
            <dt>XFeat</dt><dd><b class="big">${m}</b> matching points<div class="small muted">A review is necessary from 40 to 159</div></dd>
            <dt>Splits</dt><dd>${tag(sa)} ${tag(sb)}</dd>
            <dt>Sources</dt><dd>LabLeafVQA, FieldLeafVQA</dd></dl>`)}
          ${card('Effect', `<dl class="kv" style="grid-template-columns:100px 1fr">
            <dt>Same leaf</dt><dd>Put the images in one group${sa !== sb ? '. Hold the newer image' : ''}</dd>
            <dt>Different</dt><dd>Remove the link</dd>
            <dt>Unsure</dt><dd>Send to a second reviewer</dd></dl>`)}</div>
      </div>
      <div class="decide"><span class="spacer"></span>
        <button class="btn primary" data-act="lp" data-v="SAME LEAF"><i class="ph ph-link"></i>Same leaf<span class="kbd">1</span></button>
        <button class="btn" data-act="lp" data-v="DIFFERENT LEAF"><i class="ph ph-link-break"></i>Different<span class="kbd">2</span></button>
        <button class="btn" data-act="lp" data-v="UNSURE"><i class="ph ph-question"></i>Unsure<span class="kbd">3</span></button></div>`;
  }
};

// ================= Quarantine =================
ACTIONS.qr = (el) => { const it = openItem('quarantine'); if (it) settle(it, el.dataset.v); };
SCREENS.quarantine = {
  title: 'Quarantine', parent: ['queue', 'Queue'],
  render() {
    const it = openItem('quarantine');
    if (!it) return head('Quarantine') + emptyState('No held images to review');
    const pic = (id, split, note, rot) => `<figure style="margin:0;display:flex;flex-direction:column;gap:8px"><div class="pic" style="height:220px">${leaf(180, { rotate: rot, alt: id })}</div><figcaption><div class="row">${ref(id)}${tag(split)}</div><div class="small muted">${note}</div></figcaption></figure>`;
    return `
      ${reviewHead(it, `${esc(it.id)} matches two splits`)}
      ${card('Compare', `<div class="grid g3">
        ${pic('img_2204', 'TRAIN', 'Image a, grp_0412', 0)}
        ${pic(it.id, 'HELD', 'Image c, <b>212</b> points to a, <b>164</b> to b', 8)}
        ${pic('img_8807', 'TEST', 'Image b, frozen', -10)}</div>`)}
      ${card('grp_0412 history', `<div class="timeline">
        <div class="ev"><i class="ph ph-hash"></i><span>12-08, same hash, img_2204 ↔ img_2205</span></div>
        <div class="ev"><i class="ph ph-user"></i><span>12-09, reviewer-01, same leaf, img_0098 ↔ img_4471</span></div>
        <div class="ev"><i class="ph ph-dots-nine"></i><span>12-10, XFeat <b>212</b>, ${esc(it.id)} ↔ img_2204 (TRAIN)</span></div>
        <div class="ev"><i class="ph ph-lock-simple"></i><span>12-10, XFeat <b>164</b>, ${esc(it.id)} ↔ img_8807 (TEST) → ${tag('HELD')}</span></div></div>`,
        '<button class="btn sm ghost" data-act="group_open" data-id="${GROUP.id}">Open group<i class="ph ph-arrow-right"></i></button>')}
      <div class="decide"><span class="muted small">You cannot move a frozen TEST image</span><span class="spacer"></span>
        <button class="btn" disabled title="b is in frozen TEST"><i class="ph ph-unite"></i>Merge all</button>
        <button class="btn primary" data-act="qr" data-v="SAME LEAF"><i class="ph ph-scissors"></i>Keep with a, remove link to b</button>
        <button class="btn" data-act="qr" data-v="RELEASED"><i class="ph ph-lock-simple-open"></i>Release c</button></div>`;
  }
};

// ================= Translation review (qa_validation) =================
function qaState() { return (S.qa ||= { edit: false, text: {} }); }
function qaItem() { const it = openItem('qa_validation'); return it && { it, d: QA[it.id] }; }
function decideQa(verdict) {
  const x = qaItem(); if (!x) return;
  const st = qaState();
  st.edit = false;
  if (verdict !== 'ACCEPTED · EDITED' || !x.d) { settle(x.it, verdict); return; }
  const before = x.d.aVi;
  x.d.aVi = st.text[x.it.id];
  settle(x.it, verdict, { did: 'edited and accepted', from: before, to: x.d.aVi }, () => { x.d.aVi = before; });
}
ACTIONS.qa = (el) => decideQa(el.dataset.v);
ACTIONS.qa_edit = () => { const x = qaItem(), st = qaState(); st.edit = !st.edit; if (x?.d) st.text[x.it.id] ??= x.d.aVi; };
ACTIONS.qa_text = (el) => { qaState().text[el.dataset.key] = el.value; };
KEYS.qa_validation = { a: () => decideQa('ACCEPTED'), e: () => ACTIONS.qa_edit(), r: () => decideQa('REJECTED') };

SCREENS.qa_validation = {
  title: 'Translation', parent: ['queue', 'Queue'],
  render() {
    const x = qaItem();
    if (!x) return head('Translation') + emptyState('No translations to review');
    const { it } = x, st = qaState();
    const d = x.d || { img: null, label: '—', judge: '—', qEn: '(empty)', aEn: '(empty)', qVi: '', aVi: '', before: null, reasons: [['source', it.why]] };
    const text = st.text[it.id] ?? d.aVi;
    const changed = text !== d.aVi;
    const term = GLOSSARY.find((g) => d.aVi.includes(g.vi) || d.aEn.toLowerCase().includes(g.en.toLowerCase()));
    return `
      ${reviewHead(it, esc(it.id))}
      <div class="cols">
        <div class="wide">${card('QA pair', `${table(['Text', 'English', 'Vietnamese'], `
            <tr><td>Question</td><td>${esc(d.qEn)}</td><td>${esc(d.qVi)}</td></tr>
            <tr class="answer"><td>Answer</td><td>${esc(d.aEn)}</td><td>${st.edit ? `<textarea class="input ${changed ? 'changed' : ''}" rows="4" data-input="qa_text" data-key="${esc(it.id)}" data-live aria-label="Edit VI answer">${esc(text)}</textarea>` : hl(d.aVi, 'leaf spot')}</td></tr>`, { cls: 'fixed pair' })}`, '', false)}
          ${d.before ? card('Repair', `<div class="diff"><span class="del">${esc(d.before)}</span></div><div class="diff" style="margin-top:6px"><span class="add">${esc(d.aVi)}</span></div>`) : ''}
        </div>
        <div class="narrow">
          ${card('Image', `<div class="pic" style="height:200px">${d.img ? leaf(170, { alt: d.img }) : '<span class="muted"><i class="ph ph-image-broken" style="font-size:28px"></i><br>No image</span>'}</div><div class="row" style="margin-top:8px">${d.img ? ref(d.img) : tag('FLAG')}<span class="muted small">${esc(d.label)}</span></div>`)}
          ${card('Reasons', `<div class="timeline">${d.reasons.map(([r, t]) => `<div class="ev"><span class="pill">${esc(r)}</span><span>${esc(t)}</span></div>`).join('')}<div class="ev"><span class="pill">judge</span><span>${d.judge}</span></div></div>`, `<button class="btn sm ghost" data-act="mlflow" data-id="${it.run}" data-trace="${esc(it.id)}"><i class="ph ph-arrow-square-out"></i>Trace</button>`)}
          ${term ? card('Glossary', `<div class="row"><i class="ph ph-book-open-text"></i><b>${esc(term.key)}</b></div><div class="small">${esc(term.en)}: <b>${esc(term.vi)}</b></div>`, '<button class="btn sm ghost" data-go="glossary">Open</button>') : ''}
        </div>
      </div>
      <div class="decide"><span class="muted small">${st.edit ? (changed ? 'You have changes to save' : 'Change the Vietnamese answer') : ''}</span><span class="spacer"></span>
        ${st.edit ? `<button class="btn" data-act="qa_edit">Cancel</button><button class="btn primary" data-act="qa" data-v="ACCEPTED · EDITED" ${changed && text.trim() ? '' : 'disabled'}><i class="ph ph-floppy-disk"></i>Save edit</button>`
        : `<button class="btn primary" data-act="qa" data-v="ACCEPTED"><i class="ph ph-check"></i>Accept<span class="kbd">A</span></button>
        <button class="btn" data-act="qa_edit" ${x.d ? '' : 'disabled'}><i class="ph ph-pencil-simple"></i>Edit<span class="kbd">E</span></button>
        <button class="btn danger" data-act="qa" data-v="REJECTED"><i class="ph ph-x"></i>Reject<span class="kbd">R</span></button>`}</div>`;
  }
};

// ================= Relabel: form generated from LABEL_SCHEMA =================
const rlItem = () => RELABEL.find((r) => r.id === relabelState().sel) || RELABEL[0];
function rlDraft(item) { return (relabelState().draft[item.id] ||= { ...item.current }); }
function fieldOptions(f, draft) { return f.dependsOn ? f.optionsBy[draft[f.dependsOn]] || [] : f.options; }
function rlErrors(draft) {
  const errs = {};
  LABEL_SCHEMA.fields.forEach((f) => {
    if (f.type !== 'enum') return;
    const v = draft[f.key];
    if (f.required && !v) errs[f.key] = 'Required';
    else if (v && !fieldOptions(f, draft).includes(v)) errs[f.key] = `Not valid for ${f.dependsOn} = ${draft[f.dependsOn]}`;
  });
  return errs;
}
function rlChanges(item, draft) {
  return LABEL_SCHEMA.fields.filter((f) => f.type === 'enum' && (draft[f.key] || '') !== (item.current[f.key] || ''))
    .map((f) => [f.key, item.current[f.key] || '', draft[f.key] || '']);
}
function rlNextPending() {
  const st = relabelState(), next = RELABEL.find((r) => !st.status[r.id]);
  if (next) st.sel = next.id;
}
function rlSettleQueue(id, verdict) {
  const q = QUEUE.find((x) => x.id === id && x.kind === 'label_conflict');
  return q && settle(q, verdict, null);
}
ACTIONS.rl_sel = (el) => { relabelState().sel = el.dataset.id; };
ACTIONS.rl_field = (el) => {
  const item = rlItem(), draft = rlDraft(item);
  draft[el.dataset.key] = el.value;
  // A disease that does not exist for the new crop is cleared, not kept silently.
  LABEL_SCHEMA.fields.filter((f) => f.dependsOn === el.dataset.key).forEach((f) => {
    if (!fieldOptions(f, draft).includes(draft[f.key])) draft[f.key] = '';
  });
};
ACTIONS.rl_suggest = () => {
  const item = rlItem(), draft = rlDraft(item);
  Object.entries(item.suggest).forEach(([k, v]) => { if (k !== 'note') draft[k] = v; });
  relabelState().reason[item.id] ||= `Suggestion: ${item.suggest.note}`;
};
ACTIONS.rl_reset = () => { const item = rlItem(), st = relabelState(); st.draft[item.id] = { ...item.current }; st.reason[item.id] = ''; };
ACTIONS.rl_reason = (el) => { relabelState().reason[rlItem().id] = el.value; };
ACTIONS.rl_save = () => {
  const item = rlItem(), st = relabelState(), draft = rlDraft(item);
  const changes = rlChanges(item, draft), before = { ...item.current };
  const entry = { id: item.id, t: now(), who: 'reviewer-02', changes, reason: st.reason[item.id].trim(), schema: LABEL_SCHEMA.version };
  item.current = { ...draft };
  st.audit.unshift(entry);
  st.status[item.id] = 'RELABELED';
  st.reason[item.id] = '';
  const unsettle = rlSettleQueue(item.id, 'RELABELED');
  const labels = (k) => changes.map((c) => `${c[0]}: ${c[k] || '(empty)'}`).join(', ');
  change({ did: 'relabelled', on: item.id, from: labels(1), to: labels(2), why: entry.reason }, `${item.id}: ${changes.length} label change(s) saved`, () => {
    unsettle?.(); item.current = before; st.draft[item.id] = { ...before }; st.audit.splice(st.audit.indexOf(entry), 1); delete st.status[item.id]; st.sel = item.id;
  });
  rlNextPending();
};
ACTIONS.rl_reject = () => {
  const item = rlItem(), st = relabelState();
  const entry = { id: item.id, t: now(), who: 'reviewer-02', changes: [], reason: st.reason[item.id].trim(), schema: LABEL_SCHEMA.version, rejected: true };
  st.audit.unshift(entry);
  st.status[item.id] = 'REJECTED';
  const unsettle = rlSettleQueue(item.id, 'REJECTED');
  change({ did: 'dropped', on: item.id, from: 'In the batch', to: 'REJECTED', why: entry.reason }, `${item.id}: dropped from batch`, () => { unsettle?.(); st.audit.splice(st.audit.indexOf(entry), 1); delete st.status[item.id]; st.sel = item.id; });
  rlNextPending();
};

SCREENS.relabel = {
  title: 'Relabel',
  render() {
    const st = relabelState(), item = rlItem(), draft = rlDraft(item);
    const errs = rlErrors(draft), changes = rlChanges(item, draft);
    const reason = st.reason[item.id] || '';
    const done = st.status[item.id];
    const canSave = !done && changes.length && !Object.keys(errs).length && reason.trim();
    const trail = st.audit.filter((a) => a.id === item.id);
    const status = done ? 'Done' : !changes.length ? 'No changes' : Object.keys(errs).length ? 'Correct the fields in red' : !reason.trim() ? 'Write a reason' : 'Ready';
    const field = (f) => {
      if (f.type === 'readonly') return `<div class="field"><span class="row" style="gap:4px"><i class="ph ph-lock-simple"></i>${esc(f.label)}</span><div class="input" style="display:flex;align-items:center;background:var(--surface-2);color:var(--muted)">${esc(draft[f.key])}</div><span class="hint">Read-only</span></div>`;
      const was = item.current[f.key] || '', val = draft[f.key] || '', options = fieldOptions(f, draft);
      const list = f.required ? (val ? options : ['', ...options]) : options;
      return `<label class="field"><span>${esc(f.label)}${f.required ? ' <span class="req">*</span>' : ''}</span>
        <select class="input ${was !== val ? 'changed' : ''}" data-change="rl_field" data-key="${f.key}" ${done ? 'disabled' : ''} aria-invalid="${!!errs[f.key]}">${list.map((o) => opt(o, val, o || (f.required ? 'Select…' : '(empty)'))).join('')}</select>
        ${errs[f.key] ? `<span class="small" style="color:var(--bad)"><i class="ph ph-warning-circle"></i> ${esc(errs[f.key])}</span>` : was !== val ? `<span class="small" style="color:var(--warn)">was: ${esc(was || '(empty)')}</span>` : `<span class="hint">${esc(f.help || '')}</span>`}</label>`;
    };
    return `
      ${head('Relabel', `Label schema ${LABEL_SCHEMA.version}, ${LABEL_SCHEMA.glossary}`)}
      <div class="cols">
        <div class="narrow">
          ${card(`${relabelPending()} pending`, `<div class="steps">${RELABEL.map((r) => `<button class="step" data-act="rl_sel" data-id="${esc(r.id)}" aria-expanded="${r.id === item.id}"><i class="ph ph-image" style="color:var(--faint)"></i><span style="flex:1"><b style="font-weight:500">${esc(r.id)}</b><div class="small muted">${esc(r.why.replaceAll('_', ' '))}</div></span>${tag(st.status[r.id] || 'PENDING', false)}</button>`).join('')}</div>`, '', false)}
          ${card('Schema', table(['Field', 'Type', ['Values', 'num']], LABEL_SCHEMA.fields.map((f) => `<tr><td>${f.key}${f.required ? ' <span class="req">*</span>' : ''}</td><td class="muted">${f.type}</td><td class="num">${f.type === 'readonly' ? '–' : `<b>${fieldOptions(f, draft).filter(Boolean).length}</b>`}</td></tr>`).join('')), `<span class="pill">${LABEL_SCHEMA.version}</span>`, false)}
        </div>
        <div class="wide">
          <div class="row">${ref(item.id)}${kind(item.why)}<span class="muted">${esc(item.from)}</span><span class="spacer"></span>${done ? tag(done) : ''}</div>
          <div class="grid g2">
            ${card('Image', `<div class="pic" style="height:220px">${leaf(190, { alt: item.id, spots: item.current.disease !== 'healthy' || item.why !== 'label_conflict' })}</div>`)}
            ${card('Sources', `${table(['Source', 'Label'], item.sources.map(([s, l]) => `<tr><td>${esc(s)}</td><td><b>${esc(l)}</b></td></tr>`).join(''))}
              ${item.suggest ? `<div class="card-b" style="border-top:1px solid var(--line);background:var(--surface-2)"><div class="row"><i class="ph ph-lightbulb" style="color:var(--muted)"></i><b>Suggested</b><span>${Object.entries(item.suggest).filter(([k]) => k !== 'note').map(([k, v]) => `${k} = <b>${esc(v)}</b>`).join(', ')}</span></div><div class="small muted" style="margin:4px 0 8px">${esc(item.suggest.note)}</div><button class="btn sm" data-act="rl_suggest" ${done ? 'disabled' : ''}><i class="ph ph-magic-wand"></i>Apply</button></div>` : '<div class="card-b small muted" style="border-top:1px solid var(--line)">No suggestion</div>'}`, '', false)}
          </div>
          ${card('Labels', `<div class="grid g2" style="gap:14px">${LABEL_SCHEMA.fields.map(field).join('')}</div>
            <label class="field" style="margin-top:14px">Reason (required)<textarea class="input" rows="2" data-input="rl_reason" data-live placeholder="Example: ringed lesions" ${done ? 'disabled' : ''}>${esc(reason)}</textarea></label>`,
            `<span class="small muted">${changes.length} changed</span>`)}
          ${card('Changes', changes.length ? `<div style="display:flex;flex-direction:column;gap:6px">${changes.map(([k, a, b]) => `<div class="diff"><b style="width:130px">${k}</b><span class="del">${esc(a || '(empty)')}</span><i class="ph ph-arrow-right"></i><span class="add">${esc(b || '(empty)')}</span></div>`).join('')}</div>` : '<span class="muted">No changes</span>')}
          ${card('History', trail.length ? `<div class="timeline">${trail.map((a) => `<div class="ev"><i class="ph ${a.rejected ? 'ph-trash' : 'ph-pencil-simple-line'}"></i><span>${a.t}, ${a.who}, schema ${a.schema}: ${a.rejected ? tag('REJECTED', false) : a.changes.map(([k, x, y]) => `${k}: ${esc(x || '∅')} → <b>${esc(y || '∅')}</b>`).join(', ')}<div class="small muted">${esc(a.reason)}</div></span></div>`).join('')}</div>` : '<span class="muted small">No changes</span>')}
          <div class="decide"><span class="muted small">${status}</span><span class="spacer"></span>
            <button class="btn" data-act="rl_reset" ${done || (!changes.length && !reason) ? 'disabled' : ''}><i class="ph ph-arrow-counter-clockwise"></i>Reset</button>
            <button class="btn danger" data-act="rl_reject" ${done || !reason.trim() ? 'disabled' : ''} title="Reason required"><i class="ph ph-trash"></i>Drop image</button>
            <button class="btn primary" data-act="rl_save" ${canSave ? '' : 'disabled'}><i class="ph ph-floppy-disk"></i>Save</button></div>
        </div>
      </div>`;
  }
};
SCREENS.label_conflict = SCREENS.relabel;

// ================= Groups =================
ACTIONS.group_open = (el) => { S.group = el.dataset.id; go('group'); };
ACTIONS.grp_split = (el) => {
  const i = GROUP.images.findIndex((x) => x.id === el.dataset.id), img = GROUP.images[i];
  GROUP.images.splice(i, 1);
  change({ did: 'removed from its group', on: img.id, from: GROUP.id, to: 'No group' }, `${img.id} removed from ${GROUP.id}`, () => GROUP.images.splice(i, 0, img));
};
SCREENS.group = {
  title: 'Groups',
  opened: () => S.group,
  close() { S.group = null; },
  render() {
    const srcs = [...new Set(GROUP.images.map((x) => x.src))];
    const held = GROUP.images.filter((x) => x.split === 'HELD').length, state = held ? 'HELD' : 'OK';
    if (!S.group) return `${head('Groups')}
      ${table(['Group', 'State', 'Split', ['Images', 'num'], ['Held', 'num'], ['Sources', 'num']], `<tr data-act="group_open" data-id="${GROUP.id}">
        <td><button class="linkbtn" data-act="group_open" data-id="${GROUP.id}">${GROUP.id}</button></td><td>${status(state)}</td><td>${GROUP.split}</td>
        <td class="num"><b>${GROUP.images.length}</b></td><td class="num"><b>${held}</b></td><td class="num"><b>${srcs.length}</b></td></tr>`)}`;
    return `
      ${backTo('Groups')}
      ${head(GROUP.id, `Linked by ${GROUP.method}`)}
      ${hero(status(state), `<span class="res figs"><span><b>${GROUP.images.length}</b> images</span><span><b>${held}</b> held</span><span><b>${srcs.length}</b> sources</span><span><b>${GROUP.split}</b> split</span></span>`, '')}
      <div class="sqs">${GROUP.images.map((x, i) => `
        <section class="sq"><span class="sq-t">${esc(x.id)}</span><span class="sq-b"><span class="sq-pic">${leaf(120, { rotate: i * 9 - 12, alt: x.id })}</span><span class="muted">${esc(x.src)}, ${esc(x.how)}</span></span>
          <span class="sq-f"><span>${x.split}</span><span class="spacer"></span><button class="linkbtn" data-act="grp_split" data-id="${x.id}">Remove</button></span></section>`).join('')}</div>`;
  }
};

// ================= Blind audit =================
function auditDecide(v) {
  const a = auditState(), pair = AUDIT[a.i];
  if (!pair) return;
  a.res[pair.id] = { v, note: a.note.trim() };
  a.note = '';
  const next = AUDIT.findIndex((p) => !a.res[p.id]);
  a.i = next < 0 ? AUDIT.length : next;
  change({ did: 'graded', on: pair.id, from: 'Not graded', to: v, why: a.res[pair.id].note, sealed: true }, `${pair.id}: ${v}`, () => { delete a.res[pair.id]; a.i = AUDIT.indexOf(pair); });
}
ACTIONS.au = (el) => auditDecide(el.dataset.v);
ACTIONS.au_note = (el) => { auditState().note = el.value; };
ACTIONS.au_restart = () => { S.audit = { i: 0, res: {}, note: '' }; record({ did: 'restarted', on: 'blind audit', from: 'Graded', to: 'Not graded' }); };
KEYS.audit = { 1: () => auditDecide('CORRECT'), 2: () => auditDecide('WRONG') };

SCREENS.audit = {
  title: 'Blind audit',
  render() {
    const a = auditState(), pair = AUDIT[a.i], done = Object.keys(a.res).length;
    const missed = Object.values(a.res).filter((r) => r.v === 'WRONG').length;
    const [lo, hi] = wilson(missed, done);
    const progress = `<div class="row" style="flex-wrap:nowrap"><span class="meter" style="flex:1"><span style="width:${(done / AUDIT.length) * 100}%;background:var(--ink-2)"></span></span><span class="small">${done} / ${AUDIT.length}</span></div>`;
    const summary = card('Gate 7.8', `<dl class="kv" style="grid-template-columns:100px 1fr"><dt>Audited</dt><dd>${done}</dd><dt>Missed</dt><dd>${missed}</dd>
      <dt>Miss rate</dt><dd>${done ? `<b>${pct(missed, done)}</b>, 95% interval ${pct(lo, 1)} to ${pct(hi, 1)}` : '–'}</dd></dl>`);
    if (!pair) return `${head('Blind audit done', `${AUDIT.length} sample pairs`, '<button class="btn" data-act="au_restart"><i class="ph ph-arrow-counter-clockwise"></i>Restart</button>')}${progress}${summary}`;
    return `
      ${head('Blind audit', 'Same leaf?', '<span class="pill"><i class="ph ph-eye-slash"></i>Model score hidden</span>')}
      ${progress}
      ${card(pair.id, `<div class="grid g2">
        <div class="pic" style="height:280px">${leaf(230, { alt: 'Image A' })}</div>
        <div class="pic" style="height:280px">${leaf(230, { rotate: pair.rot, alt: 'Image B' })}</div></div>
        <label class="field" style="margin-top:12px">Note<input class="input" value="${esc(a.note)}" data-input="au_note" placeholder="optional"></label>`)}
      <div class="decide"><span class="muted small">Correct: the images show the same leaf</span><span class="spacer"></span>
        <button class="btn primary" data-act="au" data-v="CORRECT"><i class="ph ph-check"></i>Correct<span class="kbd">1</span></button>
        <button class="btn" data-act="au" data-v="WRONG"><i class="ph ph-x"></i>Wrong<span class="kbd">2</span></button></div>
      ${summary}`;
  }
};
