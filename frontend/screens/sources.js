// ================= Sources: the list, then sample rows of one source =================
// `sel` is the source on screen; null shows the list.
function srcState() { return (S.src ||= { sel: null, flag: '' }); }
ACTIONS.src_open = (el) => { Object.assign(srcState(), { sel: el.dataset.id, flag: '' }); };
ACTIONS.src_flag = (el) => { srcState().flag = el.dataset.id; };
ACTIONS.src_send = (el) => {
  const r = SOURCE_ROWS.find((x) => x.row === +el.dataset.id), sel = srcState().sel, id = `row_${r.row}`;
  const [crop, disease] = r.label.split(' · ');
  const q = r.flag === 'EMPTY Q/A' ? { p: 'P2', kind: 'qa_validation', id, why: `No question or answer in ${sel}, row ${r.row}`, run: 'run_1210b', age: 0 } : null;
  const rl = r.flag !== 'EMPTY Q/A' ? { id, why: r.flag === 'CONFLICT' ? 'label_conflict' : 'unknown', from: `${sel} row ${r.row}: ${r.raw}`,
    current: { crop, disease, capture_setting: 'unknown', acquisition: '', group_key: 'none', license: SOURCES.find((s) => s.name === sel).license },
    sources: [[sel, r.label]], suggest: null } : null;
  if (q) QUEUE.push(q);
  if (rl) RELABEL.push(rl);
  r.sent = true;
  change({ did: 'sent to review', on: id, run: 'run_1210b', from: r.flag, to: q ? 'Queue' : 'Relabel', why: `${sel}: ${r.raw}` }, `Row ${r.row} sent to ${q ? 'queue' : 'relabel'}`, () => {
    if (q) QUEUE.splice(QUEUE.indexOf(q), 1);
    if (rl) RELABEL.splice(RELABEL.indexOf(rl), 1);
    r.sent = false;
  });
};

const propList = (rows) => `<dl class="props">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>`;
function sourceProps(s) {
  const classes = classStats(s.name);
  const labels = (key) => new Set(classes.map((c) => c[key]).filter((v) => v !== 'unknown' && v !== 'healthy')).size;
  const split = [0, 1, 2].map((i) => Math.round((sum(classes.map((c) => c.split[i])) / s.images) * 100)).join(' / ');
  return `${propList([['Pairs', fmt(s.pairs)], ['Labels', `${labels('crop')} crops, ${labels('disease')} diseases`], ['Split', split], ['License', s.license], ['Bad rows', `<span ${s.err > 3 ? 'class="urgent"' : ''}>${s.err}%</span>`]])}`;
}
// Sources wait in the queue until a person starts Image Verification.
const waitingSources = () => addState().queued.filter((d) => !d.run);
ACTIONS.src_run = () => {
  const list = waitingSources(), n = sum(list.map((d) => mapFile(d).unique.length));
  const run = startRun({ name: 'Image Verification', size: `${fmt(n)} images`, steps: imageSteps(n, list.map((d) => d.name).join(', ')) });
  list.forEach((d) => { d.run = run; });
};
function queuedCard(d) {
  const done = d.run?.state === 'SUCCESS', m = mapFile(d), count = (i) => new Set(m.classes.map((c) => c.value.split('.')[i]).filter((v) => v !== 'unknown' && v !== 'healthy')).size;
  return square(d.name, `<span><b class="big">${fmt(m.unique.length)}</b> images</span>${propList([['Pairs', fmt(m.pairs)], ['Labels', `${count(0)} crops, ${count(1)} diseases`], ['Split', done ? '70 / 10 / 20' : 'After ingestion'], ['License', d.license],
    ['Bad rows', pct(SAMPLE_FILE.length - m.pairs, SAMPLE_FILE.length)]])}`, status(done ? 'INGESTED' : d.run?.state || 'QUEUED'), `data-act="as_open" data-id="${d.name}"`);
}
function sourceList() {
  return `${head('Sources', '', `<div class="row"><button class="btn" data-act="src_run" ${waitingSources().length ? '' : 'disabled'}><i class="ph ph-play"></i>Run Image Verification</button><button class="btn primary" data-act="as_new"><i class="ph ph-plus"></i>Add source</button></div>`)}
    <div class="sqs roomy">${SOURCES.map((s) => square(s.name, `<span><b class="big">${fmt(s.images)}</b> images</span>${sourceProps(s)}`,
      status(s.status), `data-act="src_open" data-id="${s.name}"`)).join('')}${addState().queued.map(queuedCard).join('')}</div>`;
}
function sourceRows(s) {
  const st = srcState(), rows = SOURCE_ROWS.filter((r) => !st.flag || r.flag === st.flag);
  const action = (r) => (r.sent ? 'Sent' : r.flag ? `<button class="btn sm" data-act="src_send" data-id="${r.row}">Send to review</button>` : '');
  return `${backTo('Sources')}
    ${head(s.name, `${s.license}, sample rows`)}
    ${hero(status(s.status), `<span class="res figs"><span><b>${fmt(s.images)}</b> images</span><span><b>${fmt(s.pairs)}</b> pairs</span><span><b>${s.err}%</b> bad rows</span></span>`, '')}
    <div class="chips">${['', 'UNKNOWN', 'CONFLICT', 'EMPTY Q/A'].map((f) => `<button class="chip" data-act="src_flag" data-id="${f}" aria-pressed="${st.flag === f}">${f ? f.charAt(0) + f.slice(1).toLowerCase().replace('q/a', 'Q/A') : 'All'}<span class="n">${SOURCE_ROWS.filter((r) => !f || r.flag === f).length}</span></button>`).join('')}</div>
    ${table([['Row', 'num'], 'State', 'Source text', 'Question', 'Label', ['<span class="sr">Actions</span>', 'act']], rows.map((r) => `<tr><td class="num">${r.row}</td><td>${status(r.flag || 'OK')}</td>
      <td>${esc(r.raw)}</td><td>${r.q ? esc(r.q) : '<span class="muted">Empty</span>'}</td><td>${esc(r.label)}</td><td class="num">${action(r)}</td></tr>`).join(''), { cls: 'fixed rows' })}`;
}
SCREENS.sources = {
  title: 'Sources',
  render() { const s = SOURCES.find((x) => x.name === srcState().sel); return s ? sourceRows(s) : sourceList(); },
  opened: () => srcState().sel,
  close() { srcState().sel = null; }
};

// ================= Dry run =================
function dryState() { return (S.dry ||= { src: 'ExpertLeafVQA', n: '50', cfg: 'configs/default.yaml', result: null, busy: false }); }
// Pairs per step in run_1208b, in the order of DRY_STEPS.
const COST_PER_PAIR = 0.0118;   // dollars, sample value
const DRY_PREV = { id: 'run_1208b', n: 50, steps: [50, 44, 40, 7] };
const DRY_STEPS = ['Translated', 'Passed by the judges', 'Passed by Jev', 'To repair'];
ACTIONS.dry_src = (el) => { dryState().src = el.value; };
ACTIONS.dry_cfg = (el) => { dryState().cfg = el.value; };
ACTIONS.dry_n = (el) => { dryState().n = el.value; };
ACTIONS.dry_run = () => {
  const d = dryState(), n = +d.n;
  d.busy = true;
  setTimeout(() => {
    const pass = (r) => Math.round(n * r);
    d.result = { n, src: d.src, steps: [n, pass(0.9), pass(0.84), pass(0.1)], hit: 0.71, cost: +(n * COST_PER_PAIR).toFixed(2), at: now() };
    d.busy = false;
    if (route() === 'dryrun') render();
  }, 900);
};

SCREENS.dryrun = {
  title: 'Dry run',
  render() {
    const d = dryState(), n = Number(d.n);
    const bad = !Number.isInteger(n) || n < 1 || n > 500;
    const r = d.result, none = '<span class="muted">–</span>';
    // Points between two pass rates, because the sample sizes can differ.
    const points = (i) => { const x = Math.round((r.steps[i] / r.n - DRY_PREV.steps[i] / DRY_PREV.n) * 100); return `${x > 0 ? '+' : ''}${x} points`; };
    const stat = (value, label) => `<div class="stat"><b>${value}</b><span>${label}</span></div>`;
    return `
      ${head('Dry run', 'A test of translation and validation on a small sample')}
      <div class="cols">
        <div class="narrow">${card('Settings', `
          <form data-submit="dry_run" style="display:flex;flex-direction:column;gap:12px">
            <label class="field">Source<select class="input" data-change="dry_src">${SOURCES.map((s) => opt(s.name, d.src)).join('')}</select></label>
            <label class="field">Pairs<input class="input" type="number" min="1" max="500" value="${esc(d.n)}" data-input="dry_n" data-live aria-invalid="${bad}"><span class="${bad ? 'msg' : 'hint'}">A whole number from 1 to 500</span></label>
            <label class="field">Config<select class="input" data-change="dry_cfg">${['configs/default.yaml', 'configs/default.yaml + prompt v4'].map((c) => opt(c, d.cfg)).join('')}</select></label>
            <div><button class="btn primary steady" ${bad || d.busy ? 'disabled' : ''}>${d.busy ? '<span class="st run"></span>Running' : '<i class="ph ph-play"></i>Run'}</button></div>
          </form>`)}</div>
        <div class="wide">
          <div class="stats three">${stat(r ? `${r.steps[2]} / ${r.n}` : '–', 'pairs passed')}${stat(r ? pct(r.hit, 1, 0) : '–', 'calls from the cache')}${stat(r ? `$${r.cost}` : '–', 'estimated cost')}</div>
          <section><h2>Steps</h2>${table(['Step', ['Pairs', 'num'], ['Rate', 'num'], [`Change from ${DRY_PREV.id}`, 'num']], DRY_STEPS.map((name, i) => `<tr><td>${name}</td>
            <td class="num">${r ? `<b>${r.steps[i]}</b>` : none}</td><td class="num">${r ? pct(r.steps[i], r.n, 0) : none}</td><td class="num">${r ? points(i) : none}</td></tr>`).join(''))}</section>
          <p class="sub">${r ? `${esc(r.src)}, ${r.at}` : 'No results'}</p>
        </div>
      </div>`;
  }
};
