// Shared run helpers and the #/runs route, which redirects to the live Dashboard run views.
const REVIEW_LABEL = { link_pair: 'image pairs', quarantine: 'held images', qa_validation: 'translations', label_conflict: 'label conflicts' };

const refreshButton = (cls, act, busy) => `<button class="btn ${cls}" data-act="${act}" ${busy ? 'disabled' : ''}><i class="ph ph-arrow-clockwise"></i>Refresh</button>`;
const figures = (text) => esc(text).replace(/\b\d[\d,]*/g, '<b>$&</b>');

function runRef(id) {
  return `<button class="ref" data-act="run_open" data-id="${esc(id)}"><i class="ph ph-flow-arrow"></i>${esc(id)}</button>`;
}

function endpointList(rows) {
  return `<details class="api"><summary>API for this screen <span class="tag">Planned</span></summary>
    <p class="sub">These paths are a proposal. The backend does not have them.</p>
    <dl>${rows.map(([m, path, what]) => `<div><dt><b data-m="${m}">${m}</b> <code>${esc(path)}</code></dt><dd>${esc(what)}</dd></div>`).join('')}</dl></details>`;
}

// Legacy summary helper still used by screens/release.js for non-gated batch rows.
function stepState(run, s, t) {
  if (t < s.start) return 'wait';
  if (t >= s.end) return 'ok';
  if (s.fail && t >= s.fail.at) return 'bad';
  return run.state === 'CANCELLED' && t >= run.head ? 'cancel' : 'run';
}
function chunksDone(s, t) { return Math.max(0, Math.min(s.chunks, Math.floor(((t - s.start) / (s.end - s.start)) * s.chunks + 1e-6))); }
function pickedAt(run, t) {
  const states = run.steps.map((s) => stepState(run, s, t));
  const active = states.findIndex((st) => st === 'bad' || st === 'run' || st === 'cancel');
  return active >= 0 ? active : Math.max(0, states.lastIndexOf('ok'));
}
function forksOf(route) {
  const forks = new Map();
  route.rules.forEach((r, k) => {
    if (!forks.has(r.to)) forks.set(r.to, { ...r, n: 0 });
    forks.get(r.to).n += route.n[k];
  });
  return [...forks.values()];
}
function sorted(run) {
  const decided = run.steps.filter((s) => s.route && s.actor === 'Decision').map((s) => forksOf(s.route));
  const count = (forks, to) => sum(forks.filter((f) => f.to === to).map((f) => f.n));
  const all = (to) => sum(decided.map((forks) => count(forks, to)));
  return decided.length ? [['passed', all('PASS'), '--s-pass'], ['to repair', count(decided.at(-1), 'REPAIR'), '--s-repair'], ['sent to review', all('HUMAN'), '--s-pending']].filter((p) => p[1]) : null;
}
function runResult(run) {
  const i = pickedAt(run, run.head), step = run.steps[i], state = stepState(run, step, run.head);
  if (state === 'bad') return progress(step.fail.done, step.fail.total, `pairs, ${step.actor}`, '--s-rejected');
  if (state === 'run' && step.chunks) return progress(chunksDone(step, run.head), step.chunks, `chunks, ${step.actor}`, '--blue');
  if (state !== 'ok') return progress(i, run.steps.length, `steps, ${step.actor}`, state === 'run' ? '--blue' : '--faint');
  const parts = sorted(run);
  return parts ? ratio(parts) : `<span class="res figs">${figures(run.steps.at(-1).out)}</span>`;
}

function runsTarget() {
  const params = new URLSearchParams(location.hash.split('?')[1]);
  const id = params.get('run') || params.get('id');
  return id ? `dashboard?run=${encodeURIComponent(id)}` : 'dashboard';
}

ACTIONS.run_open = (el) => {
  const id = el?.dataset?.id;
  go(id ? `dashboard?run=${encodeURIComponent(id)}` : 'dashboard');
};

SCREENS.runs = {
  title: 'Runs',
  panes: true,
  render() { return SCREENS.dashboard ? SCREENS.dashboard.render() : ''; },
  mount() {
    const target = '#/' + runsTarget();
    if (location.hash !== target) location.replace(target);
  }
};
