// ================= Batch report + release =================
function reportState() { return (S.report ||= { state: 'NEEDS REVIEW', note: '', log: [] }); }
const RELEASE_GATES = ['7.1', '7.3', '7.6', '7.8'];
ACTIONS.rp_note = (el) => { reportState().note = el.value; };
ACTIONS.rp_block = () => {
  const r = reportState();
  r.state = 'BLOCKED';
  r.log.unshift(`${now()} · reviewer-02 · BLOCKED · ${r.note.trim()}`);
  r.note = '';
  toast('batch_2026-12: BLOCKED');
};
ACTIONS.rp_release = () => {
  const r = reportState();
  r.state = 'RELEASED';
  r.log.unshift(`${now()} · reviewer-02 · RELEASED`);
  toast('batch_2026-12: RELEASED');
};
SCREENS.report = {
  title: 'Batch report',
  render() {
    const r = reportState(), gates = GATES.map(gateView);
    const missing = gates.filter((g) => RELEASE_GATES.includes(g.id) && g.state !== 'PASS');
    const [lo, hi] = wilson(9, 118);
    const mini = (rows) => `<table class="t"><tbody>${rows.map(([k, v]) => `<tr><td>${k}</td><td class="num">${v}</td></tr>`).join('')}</tbody></table>`;
    return `
      ${head(`batch_2026-12 ${tag(r.state)}`, `${fmt(PAIRS_TOTAL)} pairs · from run_1209a`,
        `<button class="btn primary" data-act="rp_release" ${missing.length || r.state === 'RELEASED' ? 'disabled' : ''}><i class="ph ph-rocket-launch"></i>Release</button>`)}
      ${missing.length ? `<div class="banner bad">${tag('BLOCKED')}<span>Needs PASS: ${missing.map((g) => `<b>${g.id}</b> ${tag(g.state, false)}`).join(' · ')}</span></div>` : ''}
      <div class="cols">
        <div class="wide">
          ${card('Gates', `<div class="tbl-wrap"><table class="t"><thead><tr><th>Gate</th><th>Check</th><th>Required</th><th>State</th></tr></thead><tbody>
            ${gates.map((g) => `<tr><td><b>${g.id}</b></td><td>${esc(g.name)}<div class="small muted">${esc(g.detail)}</div></td><td>${RELEASE_GATES.includes(g.id) ? '<i class="ph ph-check"></i>' : '<span class="muted">—</span>'}</td><td>${g.go ? `<button class="ref" data-go="${g.go}" style="gap:6px">${tag(g.state)}</button>` : tag(g.state)}</td></tr>`).join('')}
          </tbody></table></div>`, '', false)}
          <div class="grid g2">
            ${card('Alias leaks', `<table class="t"><thead><tr><th>Question type</th><th class="num">TRAIN</th><th class="num">VAL</th><th class="num">TEST</th></tr></thead><tbody>
              ${[['diagnosis', 0, 0, 0], ['health_status', 2, 0, 1], ['symptom', 5, 1, 0]].map(([k, ...v]) => `<tr><td>${k}</td>${v.map((x) => `<td class="num">${x ? `<b style="color:var(--warn)">${x}</b>` : 0}</td>`).join('')}</tr>`).join('')}
              </tbody></table>`, tag('NOT RUN'), false)}
            ${card('Asset rights', mini([['CC BY 4.0', '21,480'], ['CC BY-SA 4.0', '47,250'], [`CC BY-NC 4.0 ${tag('FLAG', false)}`, '5,870']]), '', false)}
            ${card('Split ledger', mini([['TRAIN', '59,812'], ['VAL', '16,902'], ['TEST (frozen)', '8,021'], ['Groups in 2 splits', `<b style="color:var(--bad)">1</b> · ${ref('grp_0412', 'group')}`]]), '', false)}
            ${card('Linker + error rate', mini([['Linker precision', '0.97'], ['Linker recall', '0.93'], ['7.6 error (9 / 118)', `${pct(9, 118)} · [${pct(lo, 1)}, ${pct(hi, 1)}]`]]), '', false)}
          </div>
        </div>
        <div class="narrow">
          ${card('Block', `<label class="field">Reason <span class="req">*</span><textarea class="input" rows="3" data-input="rp_note" data-live placeholder="e.g. 9 pairs still PENDING">${esc(r.note)}</textarea></label>
            <button class="btn danger" style="margin-top:10px" data-act="rp_block" ${r.note.trim() ? '' : 'disabled'}><i class="ph ph-hand"></i>Block</button>`)}
          ${card('History', r.log.length ? `<div class="timeline">${r.log.map((l) => `<div class="ev"><i class="ph ph-clock-counter-clockwise"></i><span>${esc(l)}</span></div>`).join('')}</div>` : '<span class="muted small">No decisions yet</span>')}
        </div>
      </div>`;
  }
};

// ================= Glossary: CRUD + version =================
function glState() { return (S.gl ||= { q: '', edit: null, draft: {}, add: { key: '', en: '', vi: '', alias: '' }, err: '', version: 7, changes: [], history: [['v7', '12-02', 'reviewer-01', '+ tomato.leaf_mold'], ['v6', '11-25', 'reviewer-02', '~ tomato.late_blight']] }); }
const GL_KEY = /^[a-z_]+\.[a-z_]+$/;
function glCheck(row, ignoreKey) {
  if (!GL_KEY.test(row.key)) return 'Key must be crop.disease (lowercase, underscores)';
  if (!row.en.trim() || !row.vi.trim()) return 'EN and VI are required';
  if (GLOSSARY.some((g) => g.key === row.key && g.key !== ignoreKey)) return `${row.key} already exists`;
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
  toast(`Added ${row.key}`, () => { GLOSSARY.splice(GLOSSARY.indexOf(row), 1); st.changes.pop(); });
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
  toast(`Updated ${row.key}`, () => { Object.assign(row, before); st.changes.pop(); });
};
ACTIONS.gl_del = (el) => {
  const st = glState(), i = GLOSSARY.findIndex((g) => g.key === el.dataset.id), row = GLOSSARY[i];
  GLOSSARY.splice(i, 1);
  st.changes.push(`− ${row.key}`);
  toast(`Deleted ${row.key}`, () => { GLOSSARY.splice(i, 0, row); st.changes.pop(); });
};
ACTIONS.gl_adopt = (el) => {
  const u = UNSEEN.find((x) => x.term === el.dataset.id), st = glState();
  st.add = { key: '', en: u.term.replace(/^\w/, (c) => c.toUpperCase()), vi: '', alias: '' };
  st.err = 'Fill in key and VI';
  setTimeout(() => document.querySelector('[data-input="gl_add_in"][data-key="key"]')?.focus());
};
ACTIONS.gl_skip = (el) => { const i = UNSEEN.findIndex((x) => x.term === el.dataset.id), u = UNSEEN[i]; UNSEEN.splice(i, 1); toast(`Skipped “${u.term}”`, () => UNSEEN.splice(i, 0, u)); };
ACTIONS.gl_version = () => {
  const st = glState();
  st.version += 1;
  st.history.unshift([`v${st.version}`, 'today', 'reviewer-02', st.changes.join(', ')]);
  st.changes = [];
  LABEL_SCHEMA.glossary = `glossary v${st.version}`;
  toast(`Saved glossary v${st.version}`);
};

SCREENS.glossary = {
  title: 'Glossary',
  render() {
    const st = glState(), q = st.q.toLowerCase();
    const rows = GLOSSARY.filter((g) => !q || [g.key, g.en, g.vi, g.alias].some((v) => v.toLowerCase().includes(q)));
    const inp = (act, key, val, ph, w) => `<input class="input" style="width:100%;min-width:${w}px" data-input="${act}" data-key="${key}" value="${esc(val)}" placeholder="${ph}" aria-label="${ph}">`;
    return `
      ${head(`Glossary v${st.version} ${st.changes.length ? tag('DRAFT') : ''}`, '',
        `<button class="btn primary" data-act="gl_version" ${st.changes.length ? '' : 'disabled'}><i class="ph ph-floppy-disk"></i>Save v${st.version + 1}${st.changes.length ? ` · ${st.changes.length}` : ''}</button>`)}
      <div class="cols">
        <div class="wide">
          <label class="find" style="width:100%;max-width:none;margin:0"><i class="ph ph-magnifying-glass"></i><input value="${esc(st.q)}" data-input="gl_q" data-live placeholder="Filter key, EN, VI, alias" aria-label="Filter glossary"></label>
          ${card(`${rows.length} terms`, `<form data-submit="gl_add"><div class="tbl-wrap"><table class="t"><thead><tr><th>Key</th><th>EN</th><th>VI</th><th>Alias</th><th></th></tr></thead><tbody>
            <tr style="background:var(--surface-2)"><td>${inp('gl_add_in', 'key', st.add.key, 'crop.disease', 130)}</td><td>${inp('gl_add_in', 'en', st.add.en, 'EN', 110)}</td><td>${inp('gl_add_in', 'vi', st.add.vi, 'VI', 110)}</td><td>${inp('gl_add_in', 'alias', st.add.alias, 'Alias', 90)}</td><td class="num"><button class="btn sm primary"><i class="ph ph-plus"></i>Add</button></td></tr>
            ${st.err && !st.edit ? `<tr><td colspan="5" class="small" style="color:var(--bad)"><i class="ph ph-warning-circle"></i> ${esc(st.err)}</td></tr>` : ''}
            ${rows.map((g) => (st.edit === g.key ? `
              <tr class="sel"><td>${inp('gl_draft', 'key', st.draft.key, 'crop.disease', 130)}</td><td>${inp('gl_draft', 'en', st.draft.en, 'EN', 110)}</td><td>${inp('gl_draft', 'vi', st.draft.vi, 'VI', 110)}</td><td>${inp('gl_draft', 'alias', st.draft.alias, 'Alias', 90)}</td>
                <td class="num" style="white-space:nowrap"><button type="button" class="btn sm primary" data-act="gl_save">Save</button> <button type="button" class="btn sm" data-act="gl_cancel">Cancel</button></td></tr>
              ${st.err ? `<tr><td colspan="5" class="small" style="color:var(--bad)"><i class="ph ph-warning-circle"></i> ${esc(st.err)}</td></tr>` : ''}`
              : `<tr><td><b style="font-weight:500">${hl(g.key, st.q)}</b></td><td>${hl(g.en, st.q)}</td><td>${hl(g.vi, st.q)}</td><td class="muted">${hl(g.alias, st.q) || '—'}</td>
                <td class="num" style="white-space:nowrap"><button type="button" class="btn sm ghost" data-act="gl_edit" data-id="${esc(g.key)}" aria-label="Edit ${esc(g.key)}"><i class="ph ph-pencil-simple"></i></button><button type="button" class="btn sm ghost" style="color:var(--bad)" data-act="gl_del" data-id="${esc(g.key)}" aria-label="Delete ${esc(g.key)}"><i class="ph ph-trash"></i></button></td></tr>`)).join('')}
            </tbody></table></div></form>`, '', false)}
        </div>
        <div class="narrow">
          ${card('unseen_term', UNSEEN.length ? `<table class="t"><tbody>${UNSEEN.map((u) => `<tr><td><b style="font-weight:500">${esc(u.term)}</b><div class="small muted">${u.n}× · ${esc(u.src)}</div></td><td class="num" style="white-space:nowrap"><button class="btn sm" data-act="gl_adopt" data-id="${esc(u.term)}">Add</button><button class="btn sm ghost" data-act="gl_skip" data-id="${esc(u.term)}">Skip</button></td></tr>`).join('')}</tbody></table>` : '<div class="card-b muted small">None</div>', '', false)}
          ${st.changes.length ? card('Unsaved', `<div class="timeline">${st.changes.map((c) => `<div class="ev"><i class="ph ph-dot-outline"></i><span>${esc(c)}</span></div>`).join('')}</div>`) : ''}
          ${card('Versions', `<div class="timeline">${st.history.map(([v, d, who, what]) => `<div class="ev"><span class="pill">${v}</span><span>${d} · ${who}<div class="small muted">${esc(what)}</div></span></div>`).join('')}</div>`)}
        </div>
      </div>`;
  }
};
