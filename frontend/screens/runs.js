// ================= Runs on the dashboard: what each step did, why, and where it sent things =================
// Everything is derived from one clock. `run.head` is how far the run has got; `cursor` is the moment
// on screen (null follows the head). render() draws the panes, paintRun() moves them to a moment.
// Raw logs and traces stay in MLflow.
const REPLAY_MS = 16000;
const ROW_H = 36, PHASE_H = 38, FORK_H = 30, LANE_GAP = 14;
const REVIEW_LABEL = { link_pair: 'image pairs', quarantine: 'held images', qa_validation: 'translations', label_conflict: 'label conflicts' };
const RUN_ICON = { RUNNING: 'run', SUCCESS: 'ok', FAILED: 'bad', CANCELLED: 'cancel' };
const STEP_WORD = { ok: 'Done', run: 'Running', bad: 'Failed', wait: 'Not started', cancel: 'Stopped', person: 'To a person', repair: 'Needs repair', none: 'No record' };

// `sel` is the run on screen; null shows the batch.
function runsState() { return (S.runs ||= { sel: null, pick: {}, follow: {}, cursor: null, playing: false, live: null }); }
const runById = (id) => RUNS.find((r) => r.id === id);
const kaggle = () => SERVICES.find((s) => s.icon === 'ph-cpu');
const mlflowUp = () => SERVICES.find((s) => s.name === 'MLflow').state !== 'DOWN';
const usesKaggle = (run) => run.steps.some((s) => s.on === 'Kaggle' && s.end > run.head);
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
function chunksDone(s, t) { return Math.max(0, Math.min(s.chunks, Math.floor(((t - s.start) / (s.end - s.start)) * s.chunks))); }

// ---------- selection ----------
function followed(run) { return run.follow.find((f) => f.id === runsState().follow[run.id]); }
// Without a pick, the step on screen is the one that needs attention at this moment.
function pickedStep(run, t) {
  const pick = runsState().pick[run.id];
  if (pick !== undefined) return pick;
  const states = run.steps.map((s) => stepState(run, s, t));
  const active = states.findIndex((st) => st === 'bad' || st === 'run' || st === 'cancel');
  return active >= 0 ? active : Math.max(0, states.lastIndexOf('ok'));
}

// ---------- branching ----------
// Rules that lead to the same place are one branch in the activity; the step pane lists every rule.
function forksOf(route) {
  const forks = new Map();
  route.rules.forEach((r, k) => {
    if (!forks.has(r.to)) forks.set(r.to, { ...r, n: 0 });
    forks.get(r.to).n += route.n[k];
  });
  return [...forks.values()];
}
function tookRule(run, i) { return followed(run)?.took[i]; }
function ruleList(run, i, st) {
  const { rules, n } = run.steps[i].route, item = followed(run), took = st === 'ok' ? tookRule(run, i) : undefined;
  const mark = (k) => (took === undefined ? '' : k < took ? 'no' : k === took ? 'yes' : 'skip');
  const word = { no: 'No', yes: 'Yes', skip: 'Skipped' };
  return `<section class="why"><h3>Which way it goes</h3><p class="muted small">Checked top to bottom. The first match wins.</p>
    <ol class="rules">${rules.map((r, k) => `<li data-m="${mark(k)}"><span>${esc(r.when)}</span><span class="to" data-s="${r.s}">${r.to}</span><span class="n">${took !== undefined ? word[mark(k)] : st === 'ok' ? fmt(n[k]) : ''}</span></li>`).join('')}</ol>
    ${item && st === 'ok' && took === undefined ? '<p class="muted small">This item did not reach these rules.</p>' : ''}</section>`;
}

// ---------- live run ----------
function startLive() {
  const R = runsState();
  if (!R.live && RUNS.some((r) => r.state === 'RUNNING')) R.live = setInterval(tickLive, 1000);
}
function tickLive() {
  const running = RUNS.filter((r) => r.state === 'RUNNING');
  if (!running.length) { clearInterval(runsState().live); runsState().live = null; return; }
  running.forEach((run) => {
    run.head = Math.min(totalOf(run), run.head + totalOf(run) / 120);
    if (run.head < totalOf(run)) return;
    Object.assign(run, { state: 'SUCCESS', when: 'just now' });
    kaggle().state = 'UP';
    toast(`${run.id}: SUCCESS`);
    if (!isTyping()) render();
  });
  if (route() === 'dashboard') paintRun();
}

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

ACTIONS.run_open = (el) => {
  Object.assign(runsState(), { sel: el.dataset.id || null, cursor: null, playing: false });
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
  if (usesKaggle(run)) kaggle().state = 'UP';
  Object.assign(run, { state: 'CANCELLED', when: 'just now' });
  Object.assign(runsState(), { cursor: null, playing: false });
  toast(`${run.id}: CANCELLED`);
};
// Resume continues the step that stopped; calls already made come back from the inference cache.
ACTIONS.run_resume = () => {
  const run = runById(runsState().sel);
  run.steps.forEach((s) => { delete s.fail; });
  Object.assign(run, { state: 'RUNNING', when: 'running' });
  Object.assign(runsState(), { cursor: null, playing: false });
  if (usesKaggle(run)) kaggle().state = 'RUNNING';
  startLive();
};
// The prototype has no Databricks workspace, so opening MLflow is a toast.
ACTIONS.mlflow = (el) => {
  const what = el.dataset.trace ? `trace ${el.dataset.trace}` : `run ${el.dataset.id}`;
  toast(mlflowUp() ? `Opens ${what} in MLflow` : `MLflow is down. ${what} is kept in data/runs/${el.dataset.id}/`);
};

// ---------- pieces ----------
function runSquare(run, selected) {
  const n = openReview(run).length;
  return square(esc(run.name), `
    <dl class="props"><dt>run</dt><dd>${run.id}</dd><dt>when</dt><dd>${esc(run.when)}</dd></dl>
    <span class="mini" aria-hidden="true">${run.steps.map((s, i) => `<i data-hue="${hueOf(s)}" data-mini="${run.id}:${i}" data-s="${stepState(run, s, run.head)}"></i>`).join('')}</span>`,
  `${stIcon(RUN_ICON[run.state])}<span>${run.state.toLowerCase()}</span><span class="spacer"></span>${n ? `${n} to review` : ''}`,
  `data-act="run_open" data-id="${run.id}" aria-pressed="${selected}"`);
}

function timeline(run) {
  const total = totalOf(run), lanes = [...new Set(run.steps.map((s) => s.actor))];
  const pos = (sec) => `${(sec / total) * 100}%`;
  const ticks = [0, 0.25, 0.5, 0.75].map((f) => `<span style="left:${f * 100}%">${clockAt(run, total * f)}</span>`).join('');
  return `<div class="tl">
    <div class="tl-names"><span></span>${lanes.map((l) => `<span><i class="hue" data-hue="${hueOf({ actor: l })}"></i>${esc(l)}</span>`).join('')}</div>
    <div class="tl-area">
      <div class="tl-ruler">${ticks}<input type="range" min="0" max="${total}" step="1" data-input="run_scrub" aria-label="Moment in the run"></div>
      ${lanes.map((l) => `<div class="tl-lane">${run.steps.map((s, i) => (s.actor === l ? `<button class="tl-bar" data-hue="${hueOf(s)}" data-act="run_step" data-step="${i}" style="left:${pos(s.start)};width:${pos(s.end - s.start)}" title="${esc(`${s.actor} ${s.did} ${s.ref}, ${duration(s.end - s.start)}`)}"><i></i></button>` : '')).join('')}</div>`).join('')}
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
    if (s.route) forksOf(s.route).forEach((f) => {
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
  const row = (k, v) => `<section class="why"><h3>${k}</h3><p>${v}</p></section>`;
  const took = st === 'wait' ? 'Not started' : st === 'ok' ? duration(s.end - s.start) : duration(Math.min(t, s.fail?.at ?? t) - s.start);
  return `
    <div><h2 class="step-name"><i class="hue" data-hue="${hueOf(s)}"></i>${esc(s.actor)}</h2><p class="sub">${esc(s.did)} ${esc(s.ref)}</p></div>
    <dl class="facts"><div><dt>State</dt><dd>${STEP_WORD[st]}</dd></div><div><dt>Time</dt><dd>${took}</dd></div><div><dt>Runs on</dt><dd>${esc(s.on)}</dd></div></dl>
    ${item ? `<section class="why item"><h3>${esc(item.id)}</h3><p>${st === 'wait' ? 'Has not reached this step.' : !note ? 'This step holds no record of it.' : st === 'ok' ? esc(note[1]) : 'In progress.'}</p></section>` : ''}
    ${st === 'bad' ? `<section class="why error"><h3>What stopped it</h3><p>${esc(s.fail.error)}</p></section>` : ''}
    ${row('Came in', esc(s.in))}
    ${row('Why', esc(s.why))}
    ${s.route ? ruleList(run, i, st) : ''}
    ${row('Went out', st === 'ok' ? esc(s.out) : st === 'run' && s.chunks ? `${chunksDone(s, t)} of ${s.chunks} chunks fetched from Kaggle` : 'Nothing yet')}
    ${kinds.length ? `<section class="why"><h3>Sent to a person</h3><div class="chips">${kinds.map((k) => {
      const n = openReview(run, [k]).length;
      return `<button class="chip" data-act="run_review" data-id="${run.id}" data-kind="${k}" ${n ? '' : 'disabled'}><i class="ph ${KIND_ICON[k]}"></i>${REVIEW_LABEL[k]}<span class="n">${n}</span></button>`;
    }).join('')}</div></section>` : ''}
    ${callDetail(s)}
    ${s.on === 'local' ? '' : `<div><button class="btn sm" data-act="mlflow" data-id="${run.id}" data-trace="${esc(`${run.id}/${s.actor}`)}"><i class="ph ph-arrow-square-out"></i>Trace in MLflow</button></div>`}`;
}

function callDetail(s) {
  const c = CALLS[s.actor];
  if (!c) return '';
  return `<section class="why"><h3>What it calls</h3><div class="call"><code>${esc(c.call)}</code><dl>
    <dt>From</dt><dd>${esc(c.by)}</dd><dt>Sends</dt><dd>${esc(c.sends)}</dd><dt>Gets</dt><dd>${esc(c.gets)}</dd>
    ${c.cache ? `<dt>Cache</dt><dd>${s.cached ? `${esc(s.cached)} calls reused` : 'Checked before every call'}</dd>` : ''}</dl></div></section>`;
}
function endpointList(run) {
  return `<section class="api"><div class="row"><h2>API for this screen</h2><span class="tag">Planned</span></div>
    <p class="sub">None of these are in the code yet. The paths are a proposal.</p>
    <dl>${endpoints(run).map(([m, path, what]) => `<div><dt><b data-m="${m}">${m}</b> <code>${esc(path)}</code></dt><dd>${esc(what)}</dd></div>`).join('')}</dl></section>`;
}

function rowText(run, i, t) {
  const s = run.steps[i], item = followed(run), st = stepState(run, s, t);
  if (item && st === 'ok' && item.path[i]) return esc(item.path[i][1]);
  return `${esc(s.did)} <span class="obj">${esc(s.ref)}</span>`;
}
function rowSide(run, i, t) {
  const s = run.steps[i], st = shownState(run, i, t);
  if (st === 'ok') return clockAt(run, s.end);
  if (st === 'bad') return s.fail.note;
  if (st === 'run' && s.chunks) return `chunk ${chunksDone(s, t)} of ${s.chunks}`;
  return st === 'wait' ? '' : STEP_WORD[st];
}

// ---------- paint ----------
function setHtml(el, html) { if (el.dataset.html !== html) { el.dataset.html = html; el.innerHTML = html; } }
function paintRun() {
  const page = document.getElementById('page'), run = runById(runsState().sel);
  if (!run) return;
  const t = momentOf(run);
  const picked = pickedStep(run, t), total = totalOf(run);
  run.steps.forEach((s, i) => {
    const state = shownState(run, i, t);
    page.querySelectorAll(`[data-step="${i}"]:not(.fork)`).forEach((el) => {
      el.dataset.s = state;
      if (el.tagName === 'BUTTON') el.setAttribute('aria-pressed', i === picked);
    });
    const done = Math.max(0, Math.min(1, (Math.min(t, s.fail?.at ?? t) - s.start) / (s.end - s.start)));
    page.querySelector(`.tl-bar[data-step="${i}"] i`).style.width = `${done * 100}%`;
    const act = page.querySelector(`.act[data-step="${i}"]`);
    setHtml(act.querySelector('.act-text'), rowText(run, i, t));
    setHtml(act.querySelector('.act-side'), rowSide(run, i, t));
    page.querySelector(`[data-mini="${run.id}:${i}"]`).dataset.s = stepState(run, s, run.head);
  });
  run.steps.forEach((s, i) => {
    if (!s.route) return;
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
  page.querySelector('#tl-head').style.left = `${(t / total) * 100}%`;
  page.querySelector('.tl-ruler input').value = t;
  page.querySelector('#moment').textContent = `${clockAt(run, t)}, ${duration(t)} in`;
  page.querySelector('#steps-done').textContent = `${run.steps.filter((s) => stepState(run, s, t) === 'ok').length} of ${run.steps.length} steps done`;
  setHtml(page.querySelector('#step-detail'), stepDetail(run, picked, t));
}

function runPanes(run) {
  const R = runsState(), item = followed(run);
  const broke = run.steps.find((s) => s.fail && run.head >= s.fail.at);
  const stopped = run.state === 'FAILED' || run.state === 'CANCELLED';
  const story = `
    ${head(esc(run.name), `${run.id}, started ${run.startAt} by ${run.by}`, `<div class="row">
      <button class="btn" data-act="run_play"><i class="ph ph-${R.playing ? 'pause' : 'play'}"></i>${R.playing ? 'Pause' : R.cursor === null ? 'Replay' : 'Play'}</button>
      ${run.state === 'RUNNING' ? '<button class="btn" data-act="run_cancel"><i class="ph ph-stop"></i>Cancel run</button>' : ''}
      ${stopped ? '<button class="btn primary" data-act="run_resume"><i class="ph ph-play-circle"></i>Resume run</button>' : ''}</div>`)}
    ${stopped ? `<div class="banner bad"><i class="ph ph-warning-circle"></i><span>${broke ? `<b>${esc(broke.actor)}</b> ${esc(broke.fail.note)}. ${esc(broke.fail.error)}` : `Cancelled ${duration(run.head)} in. Resume continues from the same point.`}</span></div>` : ''}
    ${timeline(run)}
    ${run.follow.length ? `<div class="row follow"><span class="muted">Follow</span><div class="chips"><button class="chip" data-act="run_follow" data-id="" aria-pressed="${!item}">Whole batch</button>${run.follow.map((f) => `<button class="chip" data-act="run_follow" data-id="${esc(f.id)}" aria-pressed="${f === item}">${esc(f.id)}</button>`).join('')}</div></div>` : ''}
    ${activity(run)}
    ${endpointList(run)}`;
  return pane(run.id, story, '<span id="moment"></span><button class="linkbtn" data-act="run_latest">Go to latest</button><span class="spacer"></span><span id="steps-done"></span>', 'p-story')
    + pane('Step', '<div id="step-detail" aria-live="off"></div>', '', 'p-step');
}

startLive();
