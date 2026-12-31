// ================= Batches: the run list, then one run with its gate reports =================
// `sel` is the run on screen; null shows the list.
function reportState() { return (S.report ||= { sel: null, runs: [], datasets: [], reports: [], loadedList: false, loadedRun: null, busy: false, running: false, error: '' }); }
const newBatchButton = () => '<button class="btn primary" data-go="newbatch"><i class="ph ph-plus"></i>New batch</button>';

// This screen keeps its own run list, so an automatic ID counts within it, not within the dashboard.
function reportRunName(run) {
  const st = reportState();
  return isNamed(run) ? run.run_id : `Run ${fmt(st.runs.length - st.runs.findIndex((item) => item.run_id === run.run_id))}`;
}
function reportSourceName(id) {
  return reportState().datasets.find((d) => d.dataset_id === id)?.name || `Unnamed ${id.slice(0, 6)}`;
}
const reportMode = (run) => (run.mode === 'production' ? 'Production' : 'Trial run');
const reportTime = (iso) => new Date(iso).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
// The bar uses the verdict colours of the dashboard and shows the effective status of every pair in the batch.
function reportBar(counts) {
  const parts = Object.entries(VERDICT_COLOURS).map(([key, colour]) => [key, counts[key] || 0, colour]).filter(([, n]) => n);
  return parts.length ? ratio(parts) : '<span class="muted">No verdicts</span>';
}
const GATE_NAMES = {
  '7.1': 'Every pair has a final outcome',
  same_english_source: 'Same English source',
  checked_text_unchanged: 'Checked text unchanged',
  no_incorrect_merges: 'No incorrect merges',
};
const reportTag = (report) => (report.status === 'ready_for_audit' ? 'READY FOR AUDIT' : 'BLOCKED');

// mount() runs on every render, so each loader marks its state before it fetches and never refetches.
async function loadReportList() {
  const st = reportState();
  st.busy = true;
  st.loadedList = true;
  st.error = '';
  render();
  try {
    const [runs, datasets] = await Promise.all([pipeline.request('/runs'), pipeline.request('/datasets')]);
    st.runs = runs;
    st.datasets = datasets;
  } catch (error) {
    st.error = error.message;
  } finally {
    st.busy = false;
    render();
  }
}
async function loadReportRun(runId) {
  const st = reportState();
  st.busy = true;
  st.loadedRun = runId;
  st.reports = [];
  st.error = '';
  render();
  try {
    const reports = await pipeline.request('/runs/' + encodeURIComponent(runId) + '/gates');
    if (st.sel === runId) st.reports = reports;
  } catch (error) {
    if (st.sel === runId) st.error = error.message;
  } finally {
    st.busy = false;
    render();
  }
}
ACTIONS.report_open = (el) => {
  const st = reportState();
  st.sel = el.dataset.id;
  st.reports = [];
  st.loadedRun = null;
  st.error = '';
};
ACTIONS.report_refresh = () => {
  const st = reportState();
  st.loadedList = false;
  st.loadedRun = null;
};
ACTIONS.report_run_gate = async () => {
  const st = reportState();
  const runId = st.sel;
  if (st.running || !runId) return;
  st.running = true;
  st.error = '';
  render();
  try {
    await pipeline.request('/runs/' + encodeURIComponent(runId) + '/gate', {});
    if (st.sel === runId) {
      st.loadedRun = null;
      await loadReportRun(runId);
    }
  } catch (error) {
    if (st.sel === runId) st.error = error.message;
  } finally {
    st.running = false;
    render();
  }
};

function batchList() {
  const st = reportState();
  const rows = st.runs.map((run) => `<tr data-act="report_open" data-id="${esc(run.run_id)}">
    <td><button class="linkbtn" data-act="report_open" data-id="${esc(run.run_id)}" title="${esc(run.run_id)}">${esc(reportRunName(run))}</button></td>
    <td class="one-line">${reportMode(run)}</td><td class="one-line">${esc(reportSourceName(run.dataset_id))}</td>
    <td>${status(run.status.toUpperCase())}</td><td>${reportBar(run.counts_by_status)}</td><td class="num"><b>${fmt(run.total_pairs)}</b></td></tr>`).join('');
  return `${head('Batches', '', `<div class="row">${refreshButton('sm', 'report_refresh', st.busy)}${newBatchButton()}</div>`)}
    ${st.error ? `<p role="alert" class="msg">${esc(st.error)}</p>` : ''}
    ${table(['Run', 'Type', 'Source', 'Status', 'Outcomes', ['Pairs', 'num']], rows, { cls: 'batches', empty: st.busy ? 'Loading runs…' : 'No runs yet' })}`;
}
function gateChecks(report) {
  const rows = report.results.map((result) => {
    const state = result.passed === true ? 'PASS' : result.passed === false ? 'FAIL' : 'NOT RUN';
    const violations = result.numerator === null || result.denominator === null ? '—' : `${fmt(result.numerator)} / ${fmt(result.denominator)}`;
    const findings = result.findings.map((finding) => `<li>${finding.pair_id ? `<b>${esc(finding.pair_id)}</b> ` : ''}${finding.group_id ? `<span class="muted">${esc(finding.group_id)}</span> ` : ''}${esc(finding.reason)}</li>`).join('');
    const details = `${result.reason ? `<p>${esc(result.reason)}</p>` : ''}${findings ? `<ul>${findings}</ul>` : ''}`;
    return `<tr><td>${esc(GATE_NAMES[result.gate_id] || result.gate_id)}<div class="small muted">${esc(result.gate_id)}</div></td>
      <td>${status(state)}</td><td class="num">${violations}</td><td>${details}</td></tr>`;
  }).join('');
  return card('Deterministic checks', table(['Check', 'State', ['Violations', 'num'], 'Details'], rows, { empty: 'No checks in this report' }), '', false);
}
function batchReport() {
  const st = reportState(), run = st.runs.find((item) => item.run_id === st.sel);
  if (!run) return `${backTo('Batches')}<p class="muted">Loading run…</p>`;
  const reports = st.loadedRun === st.sel ? st.reports : [];
  const report = reports[0] || null;
  const counts = report ? report.counts_by_status : run.counts_by_status;
  const note = report ? `Gate report ${idText(report.gate_run_id, 'gate run ID')} from ${esc(reportTime(report.created_at))}.` : st.busy ? 'Loading gate reports…' : 'No gate report yet.';
  const actions = `<div class="row"><button class="btn primary" data-act="report_run_gate" ${st.running || st.busy || run.status === 'running' ? 'disabled' : ''}><i class="ph ph-shield-check"></i>Run batch gate</button>${refreshButton('sm', 'report_refresh', st.busy)}</div>`;
  return `
    ${backTo('Batches')}
    ${head(`<span title="${esc(run.run_id)}">${esc(reportRunName(run))}</span>`, `${reportMode(run)}, ${fmt(run.total_pairs)} pairs from ${esc(reportSourceName(run.dataset_id))}`, actions)}
    ${st.error ? `<p role="alert" class="msg">${esc(st.error)}</p>` : ''}
    ${hero(status(report ? reportTag(report) : 'NOT RUN'), reportBar(counts), note)}
    ${report ? gateChecks(report) : ''}
    ${card('Gate history', reports.length ? `<div class="timeline">${reports.map((item) => `<div class="ev"><span>${status(reportTag(item))}<div class="small muted">${idText(item.gate_run_id, 'gate run ID')}, ${esc(reportTime(item.created_at))}</div></span></div>`).join('')}</div>` : '<span class="muted">No gate runs yet</span>', '', false)}`;
}
SCREENS.report = {
  title: 'Batches',
  render: () => (reportState().sel ? batchReport() : batchList()),
  mount() {
    const st = reportState();
    if (st.busy) return;
    if (!st.loadedList) loadReportList();
    else if (st.sel && st.loadedRun !== st.sel) loadReportRun(st.sel);
  },
  unmount() { reportState().loadedList = false; },
  opened: () => reportState().sel,
  close() {
    const st = reportState();
    st.sel = null;
    st.reports = [];
    st.loadedRun = null;
    st.error = '';
  }
};

// ================= Glossary: CRUD + version =================
function glState() { return (S.gl ||= { q: '', edit: null, draft: {}, add: { key: '', en: '', vi: '', alias: '' }, err: '', version: 0, changes: [], history: [] }); }
const GL_KEY = /^[a-z_]+\.[a-z_]+$/;
const glText = (g) => [g.en, g.vi, g.alias].filter(Boolean).join(', ');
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
