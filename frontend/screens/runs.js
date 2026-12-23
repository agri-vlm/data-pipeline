// ================= Runs on the dashboard: what each step did, why, and where it sent things =================
// Everything is derived from one clock. `run.head` is the time of the last saved record, and nothing after it is
// drawn; `cursor` is the moment on screen (null is the last record). render() draws the panes, paintRun() moves them to a moment.
// Raw logs and traces stay in MLflow.
const REPLAY_MS = 16000;
const ROW_H = 36, PHASE_H = 38, FORK_H = 30, LANE_GAP = 14;
const REVIEW_LABEL = { link_pair: 'image pairs', quarantine: 'held images', qa_validation: 'translations', label_conflict: 'label conflicts' };
const RUN_ICON = { RUNNING: 'run', SUCCESS: 'ok', FAILED: 'bad', CANCELLED: 'cancel' };
const STEP_WORD = { ok: 'Done', run: 'Running', bad: 'Failed', wait: 'Not started', cancel: 'Stopped', person: 'To review', repair: 'Needs repair', none: 'No record' };

// `sel` is the run on screen; null shows the dashboard.
function runsState() { return (S.runs ||= { sel: null, pick: {}, follow: {}, cursor: null, playing: false }); }
const runById = (id) => RUNS.find((r) => r.id === id);
const mlflowUp = () => SERVICES.find((s) => s.name === 'MLflow').state !== 'DOWN';
const openReview = (run, kinds) => QUEUE.filter((q) => q.run === run.id && (!kinds || kinds.includes(q.kind)));
function runRef(id) { return `<button class="ref" data-act="run_open" data-id="${esc(id)}"><i class="ph ph-flow-arrow"></i>${esc(id)}</button>`; }

// ---------- the clock ----------
const totalOf = (run) => Math.max(...run.steps.map((s) => s.end));
const momentOf = (run) => runsState().cursor ?? run.head;
function stepState(run, s, t) {
  if (t < s.start) return 'wait';
  if (t >= s.end) return 'ok';
  if (s.fail && t >= s.fail.at) return 'bad';
  return run.state === 'CANCELLED' && t >= run.head ? 'cancel' : 'run';
}
// The state a row shows: the step's own, or what the step did to the followed item once it is done.
function shownState(run, i, t) {
  const st = stepState(run, run.steps[i], t), item = followed(run);
  if (!item || st === 'wait') return st;
  if (!item.path[i]) return 'none';
  return st === 'ok' ? item.path[i][0] : st;
}
function duration(sec) {
  const s = Math.round(sec);
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m${s % 60 ? ` ${s % 60}s` : ''}`;
}
function clockAt(run, sec) {
  const [h, m] = run.startAt.split(':').map(Number), min = h * 60 + m + Math.floor(sec / 60);
  return `${String(Math.floor(min / 60) % 24).padStart(2, '0')}:${String(min % 60).padStart(2, '0')}`;
}
function chunksDone(s, t) { return Math.max(0, Math.min(s.chunks, Math.floor(((t - s.start) / (s.end - s.start)) * s.chunks + 1e-6))); }

// ---------- selection ----------
function followed(run) { return run.follow.find((f) => f.id === runsState().follow[run.id]); }
// Without a pick, the step on screen is the one that needs attention at this moment.
function pickedStep(run, t) {
  const pick = runsState().pick[run.id];
  return pick === undefined ? pickedAt(run, t) : pick;
}
function pickedAt(run, t) {
  const states = run.steps.map((s) => stepState(run, s, t));
  const active = states.findIndex((st) => st === 'bad' || st === 'run' || st === 'cancel');
  return active >= 0 ? active : Math.max(0, states.lastIndexOf('ok'));
}

// ---------- branching ----------
// Rules that lead to the same place are one branch in the activity; the step pane lists each reason.
function forksOf(route) {
  const forks = new Map();
  route.rules.forEach((r, k) => {
    if (!forks.has(r.to)) forks.set(r.to, { ...r, n: 0 });
    forks.get(r.to).n += route.n[k];
  });
  return [...forks.values()];
}
function tookRule(run, i) { return followed(run)?.took[i]; }
// Reads the reason recorded with each item; the rules themselves stay in the backend.
function reasonList(run, i) {
  const { rules, n } = run.steps[i].route, item = followed(run), took = tookRule(run, i);
  const rows = rules.map((r, k) => ({ ...r, n: n[k], k })).filter((r) => (item ? r.k === took : r.n));
  return rows.length ? `<section class="why"><h3>${item ? 'Decision' : 'Decisions'}</h3>
    <ul class="rules">${rows.map((r) => `<li><span>${esc(r.when)}</span><span class="to" data-s="${r.s}">${r.to}</span><span class="n">${item ? '' : fmt(r.n)}</span></li>`).join('')}</ul></section>` : '';
}

// ---------- refresh ----------
// The pipeline saves a record when a step starts, a chunk ends or a step ends. The page reads the saved records with a
// normal request; there is no stream. In the prototype each refresh finds one new record.
const READ = { at: '14:28' };
function nextRecord(run) {
  const times = run.steps.flatMap((s) => [s.start, s.end, ...Array.from({ length: s.chunks || 0 }, (_, k) => s.start + ((s.end - s.start) * (k + 1)) / s.chunks)]);
  return Math.min(...times.filter((t) => t > run.head));
}
ACTIONS.run_refresh = () => {
  READ.at = now().slice(0, 5);
  Object.assign(runsState(), { cursor: null, playing: false });
  RUNS.filter((r) => r.state === 'RUNNING').forEach((run) => {
    run.head = nextRecord(run);
    if (run.head < totalOf(run)) return;
    Object.assign(run, { state: 'SUCCESS', when: 'today' });
    record({ by: 'Pipeline', did: 'finished', on: run.id, run: run.id, from: 'RUNNING', to: 'SUCCESS' });
    toast(`${run.id}: SUCCESS`);
    if (run.then) addRun({ by: 'Pipeline', ...run.then() });
  });
};
const refreshButton = (cls = '', act = 'run_refresh', busy = false) => `<button class="btn ${cls}" data-act="${act}" ${busy ? 'disabled' : ''}><i class="ph ph-arrow-clockwise"></i>Refresh</button>`;

// ---------- replay ----------
function replay(from) {
  const R = runsState(), run = runById(R.sel);
  R.playing = true;
  R.cursor = from;
  let last = null;
  const frame = (ts) => {
    if (!R.playing || R.sel !== run.id || route() !== 'dashboard') return;
    // A hidden tab pauses frames; cap the gap so the replay does not jump on return.
    R.cursor += (Math.min(ts - (last ?? ts), 100) / REPLAY_MS) * run.head;
    last = ts;
    if (R.cursor >= run.head) { Object.assign(R, { cursor: null, playing: false }); render(); return; }
    paintRun();
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}

// `then` gives the run that follows in the same batch; the pipeline starts it when this one succeeds.
function addRun(fields) {
  const run = { id: `run_1210${String.fromCharCode(98 + RUNS.filter((r) => r.id.startsWith('run_1210')).length)}`, state: 'RUNNING', when: 'today', by: 'reviewer-02', startAt: now().slice(0, 5), head: 0, follow: [], ...fields };
  RUNS.unshift(run);
  record({ by: run.by, did: 'started', on: run.id, run: run.id, from: '', to: 'RUNNING', why: `${run.name}, ${run.size}` });
  READ.at = run.startAt;
  toast(`${run.id}: RUNNING`);
  return run;
}
// A batch or an image check starts only when a person asks for it.
function startRun(fields) {
  const run = addRun(fields);
  ACTIONS.run_open({ dataset: { id: run.id } });
  return run;
}

ACTIONS.run_open = (el) => {
  Object.assign(runsState(), { sel: el.dataset.id, cursor: null, playing: false });
  go('dashboard');
};
ACTIONS.run_step = (el) => { const R = runsState(); R.pick[R.sel] = +el.dataset.step; };
ACTIONS.run_follow = (el) => { const R = runsState(); R.follow[R.sel] = el.dataset.id; };
ACTIONS.run_play = () => {
  const R = runsState();
  if (R.playing) { R.playing = false; return; }
  delete R.pick[R.sel];
  replay(R.cursor ?? 0);
};
ACTIONS.run_latest = () => { const R = runsState(); Object.assign(R, { cursor: null, playing: false }); delete R.pick[R.sel]; };
ACTIONS.run_scrub = (el) => {
  const R = runsState(), run = runById(R.sel), t = Math.min(+el.value, run.head);
  Object.assign(R, { cursor: t >= run.head ? null : t, playing: false });
  delete R.pick[R.sel];
  paintRun();
};
ACTIONS.run_review = (el) => {
  Object.assign(queueState(), { run: el.dataset.id, kind: el.dataset.kind, p: '' });
  go('queue');
};
ACTIONS.run_cancel = () => {
  const run = runById(runsState().sel);
  record({ did: 'cancelled', on: run.id, run: run.id, from: run.state, to: 'CANCELLED' });
  Object.assign(run, { state: 'CANCELLED', when: 'today' });
  Object.assign(runsState(), { cursor: null, playing: false });
  toast(`${run.id}: CANCELLED`);
};
// Resume continues the step that stopped; calls already made come back from the inference cache.
ACTIONS.run_resume = () => {
  const run = runById(runsState().sel);
  record({ did: 'resumed', on: run.id, run: run.id, from: run.state, to: 'RUNNING' });
  run.steps.forEach((s) => { delete s.fail; });
  Object.assign(run, { state: 'RUNNING', when: 'today' });
  Object.assign(runsState(), { cursor: null, playing: false });
};
// The prototype has no Databricks workspace, so opening MLflow is a toast.
ACTIONS.mlflow = (el) => {
  const what = el.dataset.trace ? `trace ${el.dataset.trace}` : `run ${el.dataset.id}`;
  toast(mlflowUp() ? `Opens ${what} in MLflow` : `MLflow is down. ${what} is kept in data/runs/${el.dataset.id}/`);
};

// ---------- pieces ----------
// Final counts of a run that sorts pairs. A repaired pair counts once, with the result of its repair.
function sorted(run) {
  const decided = run.steps.filter((s) => s.route?.rules === DECIDE).map((s) => forksOf(s.route));
  const count = (forks, to) => sum(forks.filter((f) => f.to === to).map((f) => f.n));
  const all = (to) => sum(decided.map((forks) => count(forks, to)));
  return decided.length ? [['passed', all('PASS'), '--s-pass'], ['to repair', count(decided.at(-1), 'REPAIR'), '--s-repair'], ['sent to review', all('HUMAN'), '--s-pending']].filter((p) => p[1]) : null;
}
// What the run is doing now, where it stopped, or what came out: a bar and figures.
function runResult(run) {
  const i = pickedAt(run, run.head), step = run.steps[i], state = stepState(run, step, run.head);
  if (state === 'bad') return progress(step.fail.done, step.fail.total, `pairs, ${step.actor}`, '--s-rejected');
  if (state === 'run' && step.chunks) return progress(chunksDone(step, run.head), step.chunks, `chunks, ${step.actor}`, '--blue');
  if (state !== 'ok') return progress(i, run.steps.length, `steps, ${step.actor}`, state === 'run' ? '--blue' : '--faint');
  const parts = sorted(run);
  return parts ? ratio(parts) : `<span class="res figs">${figures(run.steps.at(-1).out)}</span>`;
}
function runNote(run) {
  const step = run.steps[pickedAt(run, run.head)], state = stepState(run, step, run.head);
  return state === 'bad' ? esc(step.fail.error) : state === 'cancel' ? `Resume starts at ${esc(step.actor)}.` : state === 'run' ? esc(ROLE[step.actor]) : '';
}
// Sets the numbers of a short text in bold.
const figures = (text) => esc(text).replace(/\b\d[\d,]*/g, '<b>$&</b>');

function timeline(run) {
  const total = run.head || 1, begun = (s) => s.start <= total, lanes = [...new Set(run.steps.filter(begun).map((s) => s.actor))];
  const pos = (sec) => `${(sec / total) * 100}%`;
  // A short run can reach the same minute at two marks; the minute shows once.
  const ticks = [0, 0.25, 0.5, 0.75].map((f) => [f, clockAt(run, total * f)]).filter(([, time], i, all) => time !== all[i - 1]?.[1]).map(([f, time]) => `<span style="left:${f * 100}%">${time}</span>`).join('');
  return `<div class="tl">
    <div class="tl-names"><span></span>${lanes.map((l) => `<span><i class="hue" data-hue="${hueOf({ actor: l })}"></i>${esc(l)}</span>`).join('')}</div>
    <div class="tl-area">
      <div class="tl-ruler">${ticks}<input type="range" min="0" max="${total}" step="1" data-input="run_scrub" aria-label="Moment in the run"></div>
      ${lanes.map((l) => `<div class="tl-lane">${run.steps.map((s, i) => (s.actor === l && begun(s) ? `<button class="tl-bar" data-hue="${hueOf(s)}" data-act="run_step" data-step="${i}" style="left:${pos(s.start)};width:${pos(Math.min(s.end, total) - s.start)}" title="${esc(`${s.actor}, ${duration(Math.min(s.end, total) - s.start)}`)}"><i></i></button>` : '')).join('')}</div>`).join('')}
      <div class="tl-head" id="tl-head"></div>
    </div></div>`;
}

// Rows have fixed heights, so the branch lines can be drawn from the data without measuring the page.
function activity(run) {
  const rows = [], nodes = [], forks = [];
  let y = 0, phase = null;
  run.steps.forEach((s, i) => {
    if (s.phase !== phase) { rows.push(`<div class="act-phase">${esc(s.phase)}</div>`); y += PHASE_H; phase = s.phase; }
    const lane = s.par ? run.steps.slice(0, i).filter((p) => p.par === s.par).length + 1 : 0;
    nodes.push({ x: 8 + lane * LANE_GAP, y: y + ROW_H / 2, par: s.par });
    rows.push(`<button class="act" data-act="run_step" data-step="${i}"><b>${esc(s.actor)}</b><span class="act-text"></span><span class="act-side"></span></button>`);
    y += ROW_H;
    // Before the step ends, nobody knows which branches it takes.
    if (s.route && s.end <= run.head) forksOf(s.route).forEach((f) => {
      forks.push({ i, to: f.to, s: f.s, y: y + FORK_H / 2 });
      rows.push(`<button class="fork" data-act="run_step" data-step="${i}" data-fork="${i}:${f.to}"><span class="to" data-s="${f.s}">${f.to}</span><b></b><span class="act-text">${esc(f.then)}</span></button>`);
      y += FORK_H;
    });
  });
  const width = Math.max(...nodes.map((n) => n.x), forks.length ? 24 : 0) + 8;
  // Steps are joined stage by stage: one node fans out to a parallel set, which then meets again.
  const sets = [];
  nodes.forEach((n, i) => { const prev = sets.at(-1); if (n.par && prev && nodes[prev[0]].par === n.par) prev.push(i); else sets.push([i]); });
  const edges = sets.slice(1).flatMap((set, k) => sets[k].flatMap((a) => set.map((b) => {
    const p = nodes[a], q = nodes[b], bend = 14;
    const d = p.x === q.x ? `M${p.x} ${p.y}V${q.y}`
      : p.x < q.x ? `M${p.x} ${p.y}C${p.x} ${p.y + bend} ${q.x} ${p.y + 4} ${q.x} ${p.y + bend + 8}V${q.y}`
        : `M${p.x} ${p.y}V${q.y - bend - 8}C${p.x} ${q.y - 4} ${q.x} ${q.y - bend} ${q.x} ${q.y}`;
    return `<path d="${d}" data-edge="${a}:${b}" data-hue="${hueOf(run.steps[q.par ? b : a])}"/>`;
  })));
  return `<div class="acts" style="--gutter:${width}px"><svg width="${width}" height="${y}" aria-hidden="true">${edges.join('')}${forks.map((f) => { const p = nodes[f.i]; return `<path d="M${p.x} ${p.y}V${f.y - 10}Q${p.x} ${f.y} ${p.x + 10} ${f.y}H${width + 4}" data-s="${f.s}" data-fork="${f.i}:${f.to}"/>`; }).join('')}${nodes.map((n, i) => `<circle cx="${n.x}" cy="${n.y}" r="4" data-hue="${hueOf(run.steps[i])}" data-step="${i}"/>`).join('')}</svg>${rows.join('')}</div>`;
}

function stepDetail(run, i, t) {
  const s = run.steps[i], st = stepState(run, s, t), item = followed(run), note = item?.path[i];
  const kinds = st === 'wait' ? [] : s.review || [];
  const row = (k, v) => `<section class="why io"><h3>${k}</h3><p>${v}</p></section>`;
  const took = st === 'wait' ? 'Not started' : st === 'ok' ? duration(s.end - s.start) : duration(Math.min(t, s.fail?.at ?? t) - s.start);
  return `
    <div><h2 class="step-name"><i class="hue" data-hue="${hueOf(s)}"></i>${esc(s.actor)}</h2><p class="sub">${ROLE[s.actor]}</p></div>
    <dl class="facts"><div><dt>State</dt><dd>${STEP_WORD[st]}</dd></div><div><dt>Time</dt><dd>${took}</dd></div><div><dt>Place</dt><dd>${esc(s.on)}</dd></div></dl>
    ${item ? `<section class="why item"><h3>${esc(item.id)}</h3><p>${st === 'wait' ? 'Not at this step.' : !note ? 'No record in this step.' : st === 'ok' ? esc(note[1]) : 'In progress.'}</p></section>` : ''}
    ${st === 'bad' ? `<section class="why error"><h3>Error</h3><p>${esc(s.fail.error)}</p></section>` : ''}
    ${row('Input', st === 'wait' ? 'Not known yet' : figures(s.in))}
    ${row('Output', st === 'ok' ? figures(s.out) : st === 'run' && s.chunks ? `<b>${chunksDone(s, t)} / ${s.chunks}</b> chunks` : 'No output')}
    ${s.route && st === 'ok' ? reasonList(run, i) : ''}
    ${kinds.length ? `<section class="why"><h3>Open reviews</h3><div class="chips">${kinds.map((k) => {
      const n = openReview(run, [k]).length;
      return `<button class="chip" data-act="run_review" data-id="${run.id}" data-kind="${k}" ${n ? '' : 'disabled'}><i class="ph ${KIND_ICON[k]}"></i>${REVIEW_LABEL[k]}<span class="n">${n}</span></button>`;
    }).join('')}</div></section>` : ''}
    ${callDetail(s)}
    ${s.on === 'local' ? '' : `<div><button class="btn sm" data-act="mlflow" data-id="${run.id}" data-trace="${esc(`${run.id}/${s.actor}`)}"><i class="ph ph-arrow-square-out"></i>Trace in MLflow</button></div>`}`;
}

function callDetail(s) {
  const c = CALLS[s.actor];
  if (!c) return '';
  return `<details class="why"><summary>What it calls</summary><div class="call"><code>${esc(c.call)}</code><dl>
    <dt>From</dt><dd>${esc(c.by)}</dd><dt>Sends</dt><dd>${esc(c.sends)}</dd><dt>Gets</dt><dd>${esc(c.gets)}</dd>
    ${c.cache ? `<dt>Cache</dt><dd>${s.cached ? `${esc(s.cached)} calls reused` : 'Used when the input is the same'}</dd>` : ''}</dl></div></details>`;
}
function endpointList(rows) {
  return `<details class="api"><summary>API for this screen <span class="tag">Planned</span></summary>
    <p class="sub">These paths are a proposal. The backend does not have them.</p>
    <dl>${rows.map(([m, path, what]) => `<div><dt><b data-m="${m}">${m}</b> <code>${esc(path)}</code></dt><dd>${esc(what)}</dd></div>`).join('')}</dl></details>`;
}

function rowText(run, i, t) {
  const s = run.steps[i], item = followed(run), st = stepState(run, s, t);
  if (item && st === 'ok' && item.path[i]) return esc(item.path[i][1]);
  if (st === 'wait') return 'Not started';
  return st === 'ok' ? `${esc(s.did)} <span class="obj">${esc(s.ref)}</span>` : `<span class="obj">${esc(s.in)}</span>`;
}
function rowSide(run, i, t) {
  const s = run.steps[i], st = shownState(run, i, t);
  if (st === 'ok') return clockAt(run, s.end);
  if (st === 'bad') return `${s.fail.done} of ${s.fail.total}`;
  if (st === 'run' && s.chunks) return `${chunksDone(s, t)} of ${s.chunks} chunks`;
  return st === 'wait' ? '' : STEP_WORD[st];
}

// ---------- paint ----------
function setHtml(el, html) {
  if (el.dataset.html === html) return;
  el.dataset.html = html;
  redraw(el, () => { el.innerHTML = html; });
}
function paintRun() {
  const page = document.getElementById('page'), run = runById(runsState().sel);
  if (!run) { setHtml(page.querySelector('#runs-body'), runRows()); return; }
  const t = momentOf(run);
  const picked = pickedStep(run, t);
  run.steps.forEach((s, i) => {
    const state = shownState(run, i, t);
    page.querySelectorAll(`[data-step="${i}"]:not(.fork)`).forEach((el) => {
      el.dataset.s = state;
      if (el.tagName === 'BUTTON') el.setAttribute('aria-pressed', i === picked);
    });
    const bar = page.querySelector(`.tl-bar[data-step="${i}"] i`), known = Math.min(s.end, run.head) - s.start;
    if (bar) bar.style.width = `${known ? Math.max(0, Math.min(1, (t - s.start) / known)) * 100 : 100}%`;
    const act = page.querySelector(`.act[data-step="${i}"]`);
    setHtml(act.querySelector('.act-text'), rowText(run, i, t));
    setHtml(act.querySelector('.act-side'), rowSide(run, i, t));
  });
  run.steps.forEach((s, i) => {
    if (!s.route || s.end > run.head) return;
    const done = stepState(run, s, t) === 'ok', took = tookRule(run, i), item = followed(run);
    forksOf(s.route).forEach((f) => {
      const on = done && (item ? took !== undefined && s.route.rules[took].to === f.to : f.n > 0);
      page.querySelectorAll(`[data-fork="${i}:${f.to}"]`).forEach((el) => { el.dataset.on = on; });
      page.querySelector(`.fork[data-fork="${i}:${f.to}"] b`).textContent = done && !item ? fmt(f.n) : '';
    });
  });
  page.querySelectorAll('[data-edge]').forEach((el) => {
    const [a, b] = el.dataset.edge.split(':').map(Number);
    // A line flows while the step it feeds is working, then settles.
    el.dataset.on = t < run.steps[a].end || t < run.steps[b].start ? 'false' : stepState(run, run.steps[b], t) === 'run' ? 'flow' : 'true';
  });
  page.querySelector('#tl-head').style.left = `${(t / (run.head || 1)) * 100}%`;
  page.querySelector('.tl-ruler input').value = t;
  page.querySelector('#moment').textContent = `${clockAt(run, t)}, ${duration(t)} in`;
  page.querySelector('#steps-done').textContent = `${run.steps.filter((s) => stepState(run, s, t) === 'ok').length} of ${run.steps.length} steps done`;
  setHtml(page.querySelector('.hero-res'), runResult(run));
  setHtml(page.querySelector('.hero-note'), runNote(run));
  setHtml(page.querySelector('#step-detail'), stepDetail(run, picked, t));
}

function runPanes(run) {
  const R = runsState(), item = followed(run);
  const stopped = run.state === 'FAILED' || run.state === 'CANCELLED';
  // The other run of the same batch: a translation leads to its validation, and back.
  const sibling = run.batch && RUNS.find((r) => r.batch === run.batch && r !== run);
  const fact = (k, v) => `<div><dt>${k}</dt><dd>${v}</dd></div>`, waiting = openReview(run).length;
  // Replay stays last, so it does not move when the button before it changes.
  const story = `
    ${backTo('Dashboard')}
    ${head(esc(run.name), `${run.id}, started ${run.startAt} by ${run.by}`, `<div class="row">
      ${run.state === 'RUNNING' ? `<span class="small muted">Updated ${READ.at}</span>${refreshButton('steady')}` : ''}
      ${run.state === 'RUNNING' ? '<button class="btn steady" data-act="run_cancel"><i class="ph ph-stop"></i>Cancel</button>' : ''}
      ${stopped ? '<button class="btn primary steady" data-act="run_resume"><i class="ph ph-play-circle"></i>Resume</button>' : ''}
      <button class="btn steady" data-act="run_play"><i class="ph ph-${R.playing ? 'pause' : 'play'}"></i>${R.playing ? 'Pause' : R.cursor === null ? 'Replay' : 'Play'}</button></div>`)}
    ${hero(status(run.state), '', '')}
    <dl class="facts wide-facts">${fact('Input', figures(run.size))}${run.state === 'RUNNING' ? fact('Last record', `<b>${clockAt(run, run.head)}</b>`) : fact('Time', `<b>${duration(run.head)}</b>`)}${fact('Open reviews', waiting ? `<button class="linkbtn" data-act="run_review" data-id="${run.id}" data-kind=""><b>${waiting}</b></button>` : '<b>0</b>')}${sibling ? fact(sibling.name, runRef(sibling.id)) : ''}${fact('Batch', run.batch ? `<button class="linkbtn" data-act="batch_open" data-id="${run.batch}">${run.batch}</button>` : 'None')}</dl>
    ${timeline(run)}
    ${run.follow.length ? `<div class="row follow"><span class="muted">Follow</span><div class="chips"><button class="chip" data-act="run_follow" data-id="" aria-pressed="${!item}">All items</button>${run.follow.map((f) => `<button class="chip" data-act="run_follow" data-id="${esc(f.id)}" aria-pressed="${f === item}">${esc(f.id)}</button>`).join('')}</div></div>` : ''}
    ${activity(run)}
    ${endpointList(endpoints(run))}`;
  return pane(run.id, story, '<span id="moment"></span><button class="linkbtn" data-act="run_latest">Go to latest</button><span class="spacer"></span><span id="steps-done"></span>', 'p-story')
    + pane('Step', '<div id="step-detail" aria-live="off"></div>', '', 'p-step');
}
