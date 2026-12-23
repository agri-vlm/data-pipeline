// ================= Dashboard: the whole project. A run or a batch shows only after the reader opens it =================
// Rows follow the order of the pipeline; runs of one stage stay newest first.
const STAGES = ['Image Verification', 'Calibration', 'Dry run', 'Translation', 'Validation'];
function runRows() {
  return [...RUNS].sort((a, b) => STAGES.indexOf(a.name) - STAGES.indexOf(b.name)).map((r) => `<tr data-act="run_open" data-id="${r.id}">
    <td><button class="linkbtn" data-act="run_open" data-id="${r.id}">${esc(r.name)}</button><div class="small muted">${r.id}</div></td>
    <td>${status(r.state)}</td><td>${figures(r.size)}${r.batch ? `<div class="small muted">${r.batch}</div>` : ''}</td><td>${runResult(r)}</td><td class="num"><b>${openReview(r).length}</b></td><td class="muted">${esc(r.when)}, ${r.startAt}</td></tr>`).join('');
}
// The one check the backend supports: does GET /health answer? The API sends no CORS header, so the page can see that an
// answer came but cannot read it.
const SERVER = 'http://127.0.0.1:8000', SERVICE_TIMEOUT = 3000;
const HEALTH = { state: '', at: '', ms: 0, busy: false };
ACTIONS.health_check = async () => {
  const start = performance.now();
  HEALTH.busy = true;
  try {
    await fetch(`${SERVER}/health`, { mode: 'no-cors', cache: 'no-store', signal: AbortSignal.timeout(SERVICE_TIMEOUT) });
    HEALTH.state = 'UP';
  } catch (_) {
    HEALTH.state = 'DOWN';
  }
  Object.assign(HEALTH, { ms: Math.round(performance.now() - start), at: now().slice(0, 5), busy: false });
  if (route() === 'dashboard' && !runsState().sel) render();
};
function serviceStrip() {
  const { state, at, ms, busy } = HEALTH, checking = busy || !state;
  return `<section><div class="head"><h2>Services</h2><span class="small muted">${at ? `Updated ${at}` : ''}</span>${refreshButton('sm', 'health_check', busy)}</div>
    <ul class="services"><li data-s="${state}"><span class="small">Pipeline API</span>${checking ? '<span class="state"><span class="st run"></span>Checking</span>' : status(state)}<span class="small muted">${checking ? '' : state === 'UP' ? `${ms} ms` : `No answer from ${SERVER}`}</span></li></ul></section>`;
}
function overview() {
  const stat = (value, label, to) => `<a class="stat" href="#/${to}"><b>${value}</b><span>${label}</span></a>`;
  const body = `
    ${head('Dashboard', 'The backend does not send data yet.', newBatchButton())}
    ${serviceStrip()}
    <div class="stats">
      ${stat(sum(backlog().map((k) => k[1])), 'items to review', 'queue')}
      ${stat(fmt(sum(SOURCES.map((s) => s.images))), `images from ${SOURCES.length} sources`, 'sources')}
      ${stat(fmt(sum(SOURCES.map((s) => s.pairs))), 'English pairs', 'sources')}
      ${stat(`${batchState() === 'RELEASED' ? 1 : 0} / ${batchRuns().length}`, 'batches released', 'report')}
    </div>
    <section><div class="head"><h2>Runs</h2></div>${table(['Run', 'State', 'Input', 'Result', ['Open reviews', 'num'], 'Started'], runRows(), { cls: 'runs', id: 'runs-body', empty: 'No runs yet' })}</section>
    ${edaSection(false)}
    ${endpointList([['GET', `${API}/health/services`, 'State and answer time of each service'], ['GET', `${API}/runs`, 'Runs'], ['GET', `${API}/sources/stats`, 'Class counts of the source images']])}`;
  return pane('Overview', body, '', 'p-story');
}

SCREENS.dashboard = {
  title: 'Dashboard',
  panes: true,
  render() {
    const run = runById(runsState().sel);
    return run ? runPanes(run) : overview();
  },
  mount(page, first) {
    if (first) ACTIONS.health_check();
    paintRun();
  },
  unmount() { Object.assign(runsState(), { cursor: null, playing: false }); edaState().find = ''; },
  opened: () => runById(runsState().sel)?.id,
  close() { Object.assign(runsState(), { sel: null, cursor: null, playing: false }); }
};
