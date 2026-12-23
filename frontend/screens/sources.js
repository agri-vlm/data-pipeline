// ================= Sources + row preview =================
function srcState() { return (S.src ||= { sel: 'ExpertLeafVQA', flag: '' }); }
ACTIONS.src_sel = (el) => { srcState().sel = el.dataset.id; };
ACTIONS.src_flag = (el) => { srcState().flag = el.dataset.id; };
ACTIONS.src_send = (el) => {
  const r = SOURCE_ROWS.find((x) => x.row === +el.dataset.id), sel = srcState().sel, id = `row_${r.row}`;
  const [crop, disease] = r.label.split(' · ');
  const q = r.flag === 'EMPTY Q/A' ? { p: 'P2', kind: 'qa_validation', id, why: `EMPTY Q/A · ${sel} row ${r.row}`, run: 'run_1210b', age: 0 } : null;
  const rl = r.flag !== 'EMPTY Q/A' ? { id, why: r.flag === 'CONFLICT' ? 'label_conflict' : 'unknown', from: `${sel} row ${r.row}: ${r.raw}`,
    current: { crop, disease, capture_setting: 'unknown', acquisition: '', group_key: 'none', license: SOURCES.find((s) => s.name === sel).license },
    sources: [[sel, r.label]], suggest: null } : null;
  if (q) QUEUE.push(q);
  if (rl) RELABEL.push(rl);
  r.sent = true;
  toast(`Row ${r.row} sent to ${q ? 'queue' : 'relabel'}`, () => {
    if (q) QUEUE.splice(QUEUE.indexOf(q), 1);
    if (rl) RELABEL.splice(RELABEL.indexOf(rl), 1);
    r.sent = false;
  });
};

SCREENS.sources = {
  title: 'Sources',
  render() {
    const st = srcState();
    const flags = ['', 'UNKNOWN', 'CONFLICT', 'EMPTY Q/A'];
    const rows = SOURCE_ROWS.filter((r) => !st.flag || r.flag === st.flag);
    return `
      ${head('Sources', '', '<button class="btn" data-go="dryrun"><i class="ph ph-flask"></i>Dry run</button>')}
      <div class="sqs">${SOURCES.map((s) => square(s.name, `
        <dl class="props"><dt>images</dt><dd>${fmt(s.images)}</dd><dt>pairs</dt><dd>${fmt(s.pairs)}</dd><dt>crops</dt><dd>${s.crops}</dd><dt>diseases</dt><dd>${s.diseases}</dd>
        <dt>split</dt><dd>${s.split.join(' / ')}</dd><dt>license</dt><dd>${s.license}</dd></dl>`,
        `<span>${s.status.toLowerCase()}</span><span class="spacer"></span><span ${s.err > 3 ? 'style="color:var(--bad)"' : ''}>${s.err}% bad rows</span>`,
        `data-act="src_sel" data-id="${s.name}" aria-pressed="${s.name === st.sel}"`)).join('')}</div>
      ${card(`Rows · ${st.sel}`, `
        <div class="card-b" style="border-bottom:1px solid var(--line)"><div class="chips">${flags.map((f) => `<button class="chip" data-act="src_flag" data-id="${f}" aria-pressed="${st.flag === f}">${f || 'All'}<span class="n">${SOURCE_ROWS.filter((r) => !f || r.flag === f).length}</span></button>`).join('')}</div></div>
        <div class="tbl-wrap"><table class="t"><thead><tr><th class="num">Row</th><th>Raw</th><th>Question</th><th>Label</th><th>Flag</th><th></th></tr></thead><tbody>
        ${rows.map((r) => `<tr><td class="num muted">${r.row}</td><td>${esc(r.raw)}</td><td>${r.q ? esc(r.q) : '<span class="muted">(empty)</span>'}</td><td>${esc(r.label)}</td><td>${r.flag ? tag(r.flag) : ''}</td>
          <td class="num">${r.sent ? tag('QUEUED') : r.flag ? `<button class="btn sm" data-act="src_send" data-id="${r.row}"><i class="ph ph-paper-plane-tilt"></i>Send to review</button>` : ''}</td></tr>`).join('')}
        </tbody></table></div>`, '<span class="small muted">sample rows</span>', false)}`;
  }
};

// ================= Dry run =================
function dryState() { return (S.dry ||= { src: 'ExpertLeafVQA', n: '50', cfg: 'configs/default.yaml', result: null, cmp: false, busy: false }); }
const DRY_PREV = { n: 50, steps: [44, 41, 40, 3], hit: 0.58, cost: 0.61 };
ACTIONS.dry_src = (el) => { dryState().src = el.value; };
ACTIONS.dry_cfg = (el) => { dryState().cfg = el.value; };
ACTIONS.dry_n = (el) => { dryState().n = el.value; };
ACTIONS.dry_cmp = () => { dryState().cmp = !dryState().cmp; };
ACTIONS.dry_run = () => {
  const d = dryState(), n = +d.n;
  d.busy = true;
  setTimeout(() => {
    const pass = (r) => Math.round(n * r);
    d.result = { n, src: d.src, steps: [pass(0.9), pass(0.84), pass(0.82), pass(0.06)], hit: 0.71, cost: +(n * 0.0118).toFixed(2), at: now() };
    d.busy = false;
    if (route() === 'dryrun') render();
  }, 900);
};

SCREENS.dryrun = {
  title: 'Dry run',
  render() {
    const d = dryState(), n = Number(d.n);
    const bad = !Number.isInteger(n) || n < 1 || n > 500;
    const r = d.result;
    const names = ['Translate EN → VI', 'Judge (3 models)', 'Jev (terms)', 'Needs REPAIR'];
    const delta = (v, prev) => { const x = v - prev; return `<span class="small ${x > 0 ? '' : 'muted'}">${x > 0 ? '+' : ''}${x}</span>`; };
    return `
      ${head('Dry run', 'Generation + Validation on a sample · cached')}
      <div class="cols">
        <div class="narrow">${card('Config', `
          <form data-submit="dry_run" style="display:flex;flex-direction:column;gap:12px">
            <label class="field">Source<select class="input" data-change="dry_src">${SOURCES.map((s) => opt(s.name, d.src)).join('')}</select></label>
            <label class="field">Samples <span class="muted">(1–500)</span><input class="input" type="number" min="1" max="500" value="${esc(d.n)}" data-input="dry_n" data-live aria-invalid="${bad}">${bad ? '<span class="small" style="color:var(--bad)">Whole number, 1–500</span>' : ''}</label>
            <label class="field">Config<select class="input" data-change="dry_cfg">${['configs/default.yaml', 'configs/default.yaml + prompt v4'].map((c) => opt(c, d.cfg)).join('')}</select></label>
            <div class="row"><button class="btn primary" ${bad || d.busy ? 'disabled' : ''}>${d.busy ? '<span class="st run"></span>Running' : '<i class="ph ph-play"></i>Run'}</button>
            <button type="button" class="btn" data-act="dry_cmp" aria-pressed="${d.cmp}" ${r ? '' : 'disabled'}><i class="ph ph-git-diff"></i>Compare</button></div>
          </form>`)}</div>
        <div class="wide">${r ? `
          <div class="grid g3">
            <div class="tile"><div class="lbl">PASS after Jev</div><div class="v">${r.steps[2]} / ${r.n}</div><div class="small muted">${pct(r.steps[2], r.n)}</div></div>
            <div class="tile"><div class="lbl">Cache hit</div><div class="v">${pct(r.hit, 1, 0)}</div><div class="small muted">${d.cmp ? `prev ${pct(DRY_PREV.hit, 1, 0)}` : 'local disk'}</div></div>
            <div class="tile"><div class="lbl">Est. cost</div><div class="v">$${r.cost}</div><div class="small muted">${d.cmp ? `prev $${DRY_PREV.cost} / ${DRY_PREV.n}` : `≈ $${((r.cost / r.n) * 1000).toFixed(1)} per 1k`}</div></div>
          </div>
          ${card(`Steps · ${esc(r.src)} · ${r.at}`, `<table class="t"><thead><tr><th>Step</th><th class="num">Pass</th><th class="num">Rate</th>${d.cmp ? '<th class="num">vs run_1208b</th>' : ''}</tr></thead><tbody>
            ${names.map((nm, i) => `<tr><td>${nm}</td><td class="num">${r.steps[i]} / ${r.n}</td><td class="num">${pct(r.steps[i], r.n)}</td>${d.cmp ? `<td class="num">${delta(r.steps[i], DRY_PREV.steps[i])}</td>` : ''}</tr>`).join('')}
          </tbody></table>`, '', false)}` : '<div class="card card-b" style="text-align:center;padding:48px 16px"><i class="ph ph-flask" style="font-size:32px;color:var(--faint)"></i><p class="muted">No results yet.</p></div>'}
        </div>
      </div>`;
  }
};
