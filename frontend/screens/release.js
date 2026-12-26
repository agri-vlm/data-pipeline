// ================= Batches: the list, then one batch with its gates and its release =================
const RELEASE_GATES = ['7.1', '7.3', '7.6', '7.8'];
// `sel` is the batch on screen; null shows the list.
function reportState() { return (S.report ||= { sel: null, state: '', note: '', log: [] }); }
const gatesMissing = () => GATES.map(gateView).filter((g) => RELEASE_GATES.includes(g.id) && g.state !== 'PASS');
// A reviewer's decision wins; before that the gates decide.
const batchState = () => reportState().state || (gatesMissing().length ? 'NEEDS REVIEW' : 'READY');
// Only GATE_BATCH has gate results; the others open on their run.
// A batch has several runs; its latest run speaks for it.
const batchRuns = () => RUNS.filter((r, i) => r.batch && RUNS.findIndex((x) => x.batch === r.batch) === i);
const newBatchButton = () => '<button class="btn primary" data-go="newbatch"><i class="ph ph-plus"></i>New batch</button>';
ACTIONS.batch_open = (el) => {
  const { id } = el.dataset;
  if (id !== GATE_BATCH) return ACTIONS.run_open({ dataset: { id: batchRuns().find((r) => r.batch === id).id } });
  reportState().sel = id;
  go('report');
};
ACTIONS.rp_note = (el) => { reportState().note = el.value; };
function decideBatch(did, to, why = '') {
  const r = reportState();
  record({ did, on: GATE_BATCH, from: batchState(), to, why });
  r.state = to;
  r.log.unshift({ t: now(), to, why });
  toast(`${GATE_BATCH}: ${to}`);
}
ACTIONS.rp_block = () => { const r = reportState(); decideBatch('blocked', 'BLOCKED', r.note.trim()); r.note = ''; };
ACTIONS.rp_release = () => decideBatch('released', 'RELEASED');

const gatesPassed = () => progress(RELEASE_GATES.length - gatesMissing().length, RELEASE_GATES.length, 'required gates passed', '--s-pass');
function batchList() {
  const row = (run) => {
    const gated = run.batch === GATE_BATCH;
    return `<tr data-act="batch_open" data-id="${run.batch}">
      <td><button class="linkbtn" data-act="batch_open" data-id="${run.batch}">${run.batch}</button><div class="small muted">${run.id}</div></td>
      <td>${status(gated ? batchState() : run.state)}</td><td>${gated ? outcomeBar() : runResult(run)}</td><td>${gated ? gatesPassed() : '<span class="muted">Not run</span>'}</td><td class="num"><b>${run.size.split(' ')[0]}</b></td></tr>`;
  };
  return `${head('Batches', '', newBatchButton())}
    ${table(['Batch', 'State', 'Outcomes', 'Gates', ['Pairs', 'num']], batchRuns().map(row).join(''), { cls: 'batches', empty: 'No batches yet' })}`;
}
function batchReport() {
  const r = reportState(), state = batchState(), missing = gatesMissing(), run = RUNS.find((x) => x.batch === r.sel);
  const bold = (v) => `<b>${v}</b>`;
  const small = (title, heads, rows, extra) => card(title, table(heads, rows.map((cells) => `<tr>${cells.map((c, i) => `<td ${i ? 'class="num"' : ''}>${c}</td>`).join('')}</tr>`).join(''), { empty: 'Not measured' }), extra, false);
  return `
    ${backTo('Batches')}
    ${head(r.sel, `${fmt(PAIRS_TOTAL)} pairs from ${runRef(run.id)}`,
      `<button class="btn primary" data-act="rp_release" ${missing.length || state === 'RELEASED' ? 'disabled' : ''}><i class="ph ph-rocket-launch"></i>Release</button>`)}
    ${hero(status(state), outcomeBar(), missing.length ? `Release needs gates ${missing.map((g) => g.id).join(', ')}.` : '')}
    <div class="cols">
      <div class="wide">
        ${card('Gates', table(['Gate', 'State', 'Result', 'Required'], GATES.map(gateView).map((g) => `<tr>
          <td>${g.go ? `<button class="linkbtn" data-go="${g.go}">${esc(g.name)}</button>` : esc(g.name)}<div class="small muted">${g.id}</div></td>
          <td>${status(g.state)}</td><td>${figures(g.detail)}</td><td>${RELEASE_GATES.includes(g.id) ? 'Yes' : '<span class="muted">No</span>'}</td></tr>`).join('')), '', false)}
        <div class="grid g2">
          ${small('Alias leaks', ['Question type', ['TRAIN', 'num'], ['VAL', 'num'], ['TEST', 'num']],
            ALIAS_LEAKS.map(([k, ...v]) => [k, ...v.map(bold)]))}
          ${small('Asset rights', ['License', ['Images', 'num']], SOURCES.map((s) => [`${s.license} ${s.license.includes('NC') ? tag('FLAG') : ''}`, bold(fmt(s.images))]))}
          ${small('Split ledger', ['Split', ['Samples', 'num']], ['TRAIN', 'VAL', 'TEST (frozen)'].map((k, i) => [k, bold(fmt(sum(classStats(sourceSamples(), []).map((c) => c.split[i]))))]))}
          ${small('Quality', ['Measure', ['Value', 'num']], QUALITY.map(([k, v]) => [esc(k), bold(esc(v))]))}
        </div>
      </div>
      <div class="narrow">
        ${card('Block', `<label class="field">Reason (required)<textarea class="input" rows="3" data-input="rp_note" data-live placeholder="Example: 3 pairs are pending">${esc(r.note)}</textarea></label>
          <button class="btn danger" style="margin-top:10px" data-act="rp_block" ${r.note.trim() ? '' : 'disabled'}><i class="ph ph-hand"></i>Block</button>`)}
        ${card('History', r.log.length ? `<div class="timeline">${r.log.map((l) => `<div class="ev"><span>${status(l.to)}<div class="small muted">${l.t}, ${REVIEWER}</div>${esc(l.why)}</span></div>`).join('')}</div>` : '<span class="muted">No decisions</span>')}
      </div>
    </div>
    ${edaSection(true)}`;
}
SCREENS.report = {
  title: 'Batches',
  render: () => (reportState().sel ? batchReport() : batchList()),
  unmount() { edaState().find = ''; },
  opened: () => reportState().sel,
  close() { reportState().sel = null; }
};

// ================= Glossary: CRUD + version =================
function glState() { return (S.gl ||= { q: '', edit: null, draft: {}, add: { key: '', en: '', vi: '', alias: '' }, err: '', version: 0, changes: [], history: [] }); }
const GL_KEY = /^[a-z_]+\.[a-z_]+$/;
const glText = (g) => [g.en, g.vi, g.alias].filter(Boolean).join(' · ');
function glCheck(row, ignoreKey) {
  if (!GL_KEY.test(row.key)) return 'Write the key as crop.disease, in lowercase.';
  if (!row.en.trim() || !row.vi.trim()) return 'Write the English term and the Vietnamese term.';
  if (GLOSSARY.some((g) => g.key === row.key && g.key !== ignoreKey)) return `${row.key} is already in the glossary.`;
  return '';
}
ACTIONS.gl_q = (el) => { glState().q = el.value; };
ACTIONS.gl_add_in = (el) => { glState().add[el.dataset.key] = el.value; };
ACTIONS.gl_add = () => {
  // Enter inside the edit row submits the same form; treat it as saving that row.
  if (glState().edit) return ACTIONS.gl_save();
  const st = glState(), row = { ...st.add, key: st.add.key.trim() };
  st.err = glCheck(row);
  if (st.err) return;
  GLOSSARY.unshift(row);
  st.changes.push(`+ ${row.key}`);
  st.add = { key: '', en: '', vi: '', alias: '' };
  const term = UNSEEN.findIndex((u) => u.term.toLowerCase() === row.en.toLowerCase());
  if (term >= 0) UNSEEN.splice(term, 1);
  change({ did: 'added', on: row.key, to: glText(row) }, `Added ${row.key}`, () => { GLOSSARY.splice(GLOSSARY.indexOf(row), 1); st.changes.pop(); });
};
ACTIONS.gl_edit = (el) => { const st = glState(); st.edit = el.dataset.id; st.draft = { ...GLOSSARY.find((g) => g.key === st.edit) }; st.err = ''; };
ACTIONS.gl_draft = (el) => { glState().draft[el.dataset.key] = el.value; };
ACTIONS.gl_cancel = () => { const st = glState(); st.edit = null; st.err = ''; };
ACTIONS.gl_save = () => {
  const st = glState(), row = GLOSSARY.find((g) => g.key === st.edit), before = { ...row };
  st.err = glCheck(st.draft, st.edit);
  if (st.err) return;
  Object.assign(row, st.draft);
  st.changes.push(`~ ${row.key}`);
  st.edit = null;
  change({ did: 'edited', on: row.key, from: glText(before), to: glText(row) }, `Updated ${row.key}`, () => { Object.assign(row, before); st.changes.pop(); });
};
ACTIONS.gl_del = (el) => {
  const st = glState(), i = GLOSSARY.findIndex((g) => g.key === el.dataset.id), row = GLOSSARY[i];
  GLOSSARY.splice(i, 1);
  st.changes.push(`− ${row.key}`);
  change({ did: 'deleted', on: row.key, from: glText(row), to: 'Deleted' }, `Deleted ${row.key}`, () => { GLOSSARY.splice(i, 0, row); st.changes.pop(); });
};
ACTIONS.gl_adopt = (el) => {
  const u = UNSEEN.find((x) => x.term === el.dataset.id), st = glState();
  st.add = { key: '', en: u.term.replace(/^\w/, (c) => c.toUpperCase()), vi: '', alias: '' };
  st.err = 'Write the key and the Vietnamese term.';
  setTimeout(() => document.querySelector('[data-input="gl_add_in"][data-key="key"]')?.focus());
};
ACTIONS.gl_skip = (el) => { const i = UNSEEN.findIndex((x) => x.term === el.dataset.id), u = UNSEEN[i]; UNSEEN.splice(i, 1); change({ did: 'skipped the term', on: u.term, from: `Unseen, ${u.n} uses`, to: 'Skipped' }, `Skipped “${u.term}”`, () => UNSEEN.splice(i, 0, u)); };
ACTIONS.gl_version = () => {
  const st = glState();
  st.version += 1;
  st.history.unshift([`v${st.version}`, 'today', REVIEWER, st.changes.join(', ')]);
  record({ did: 'saved', on: 'glossary', from: `v${st.version - 1}`, to: `v${st.version}`, why: st.changes.join(', ') });
  st.changes = [];
  LABEL_SCHEMA.glossary = `glossary v${st.version}`;
  toast(`Saved glossary v${st.version}`);
};

SCREENS.glossary = {
  title: 'Glossary',
  render() {
    const st = glState(), q = st.q.toLowerCase();
    const rows = GLOSSARY.filter((g) => !q || [g.key, g.en, g.vi, g.alias].some((v) => v.toLowerCase().includes(q)));
    const inp = (act, key, val, ph) => `<input class="input" data-input="${act}" data-key="${key}" value="${esc(val)}" placeholder="${ph}" aria-label="${ph}">`;
    const cells = (act, row) => [['key', 'crop.disease'], ['en', 'English'], ['vi', 'Vietnamese'], ['alias', 'Alias']].map(([k, ph]) => `<td>${inp(act, k, row[k], ph)}</td>`).join('');
    const addRow = `<tr class="add">${cells('gl_add_in', st.add)}<td class="num"><button class="btn sm primary" disabled title="${NO_API}"><i class="ph ph-plus"></i>Add</button></td></tr>`;
    const termRow = (g) => (st.edit === g.key
      ? `<tr class="sel">${cells('gl_draft', st.draft)}<td class="num"><button type="button" class="btn sm primary" data-act="gl_save">Save</button> <button type="button" class="btn sm" data-act="gl_cancel">Cancel</button></td></tr>`
      : `<tr><td><b>${hl(g.key, st.q)}</b></td><td>${hl(g.en, st.q)}</td><td>${hl(g.vi, st.q)}</td><td class="muted">${hl(g.alias, st.q)}</td>
        <td class="num"><button type="button" class="btn sm ghost" data-act="gl_edit" data-id="${esc(g.key)}" aria-label="Edit ${esc(g.key)}"><i class="ph ph-pencil-simple"></i></button><button type="button" class="btn sm ghost" style="color:var(--bad)" data-act="gl_del" data-id="${esc(g.key)}" aria-label="Delete ${esc(g.key)}"><i class="ph ph-trash"></i></button></td></tr>`);
    const unseenRow = (u) => `<tr><td><b>${esc(u.term)}</b><div class="small muted">${esc(u.src)}</div></td><td class="num"><b>${u.n}</b></td>
      <td class="num"><button class="btn sm" data-act="gl_adopt" data-id="${esc(u.term)}">Add</button> <button class="btn sm ghost" data-act="gl_skip" data-id="${esc(u.term)}">Skip</button></td></tr>`;
    return `
      ${head(`Glossary ${st.version ? `v${st.version}` : ''} ${st.changes.length ? tag('DRAFT') : ''}`, '',
        `<button class="btn primary" data-act="gl_version" ${st.changes.length ? '' : 'disabled'}><i class="ph ph-floppy-disk"></i>Save v${st.version + 1}</button>`)}
      <div class="cols">
        <div class="wide">
          <label class="find" style="width:100%;max-width:none;margin:0"><i class="ph ph-magnifying-glass"></i><input value="${esc(st.q)}" data-input="gl_q" data-live placeholder="Find a term" aria-label="Find a term"></label>
          ${card(`${rows.length} terms`, `<form data-submit="gl_add">${table(['Key', 'English', 'Vietnamese', 'Alias', ['<span class="sr">Actions</span>', 'act']], addRow + rows.map(termRow).join(''), { cls: 'fixed terms', empty: 'No terms yet' })}</form>`, st.err ? `<span class="msg" role="alert">${esc(st.err)}</span>` : `<span class="small muted">${NO_API}</span>`, false)}
        </div>
        <div class="narrow">
          ${card('New terms in the sources', table(['Term', ['Uses', 'num'], ['<span class="sr">Actions</span>', 'act']], UNSEEN.map(unseenRow).join(''), { empty: 'No new terms' }), '', false)}
          ${card('Changes to save', st.changes.length ? `<div class="timeline">${st.changes.map((c) => `<div class="ev"><span>${esc(c)}</span></div>`).join('')}</div>` : '<span class="muted">No changes</span>')}
          ${card('Versions', !st.history.length ? noData('No versions yet') : `<div class="timeline">${st.history.map(([v, d, who, what]) => `<div class="ev"><span class="pill">${v}</span><span>${d}, ${who}<div class="small muted">${esc(what)}</div></span></div>`).join('')}</div>`)}
        </div>
      </div>`;
  }
};
