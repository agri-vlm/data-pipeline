// ================= Dashboard: the whole project. A run or a batch shows only after the reader opens it =================
// Rows follow the order of the pipeline; runs of one stage stay newest first.
const STAGES = ['Image Verification', 'Calibration', 'Dry run', 'Translation', 'Validation'];
function runRows() {
  return [...RUNS].sort((a, b) => STAGES.indexOf(a.name) - STAGES.indexOf(b.name)).map((r) => `<tr data-act="run_open" data-id="${r.id}">
    <td><button class="linkbtn" data-act="run_open" data-id="${r.id}">${esc(r.name)}</button><div class="small muted">${r.id}</div></td>
    <td>${status(r.state)}</td><td>${figures(r.size)}${r.batch ? `<div class="small muted">${r.batch}</div>` : ''}</td><td>${runResult(r)}</td><td class="num"><b>${openReview(r).length}</b></td><td class="muted">${esc(r.when)}, ${r.startAt}</td></tr>`).join('');
}
// The last known state shows at once; a check updates each service when that service answers.
const HEALTH = { at: '14:28', waiting: new Set() };
ACTIONS.health_check = () => {
  SERVICES.forEach((s) => {
    HEALTH.waiting.add(s);
    setTimeout(() => { HEALTH.waiting.delete(s); HEALTH.at = now().slice(0, 5); if (route() === 'dashboard' && !runsState().sel) render(); }, Math.min(s.ms, SERVICE_TIMEOUT));
  });
};
function serviceStrip() {
  const speed = (s) => (s.state === 'DOWN' ? `No answer in ${SERVICE_TIMEOUT / 1000} s` : `${s.ms < 1000 ? `${s.ms} ms` : `${s.ms / 1000} s`}${s.note ? `, ${s.note}` : ''}`);
  return `<section><div class="head"><h2>Services</h2><span class="small muted">Updated ${HEALTH.at}</span>${refreshButton('sm', 'health_check', HEALTH.waiting.size)}</div>
    <ul class="services">${SERVICES.map((s) => `<li data-s="${s.state}"><span class="small">${esc(s.name)}</span>${HEALTH.waiting.has(s) ? '<span class="state"><span class="st run"></span>Checking</span>' : status(s.state)}<span class="small muted">${speed(s)}</span></li>`).join('')}</ul></section>`;
}
function overview() {
  const stat = (value, label, to) => `<a class="stat" href="#/${to}"><b>${value}</b><span>${label}</span></a>`;
  const body = `
    ${head('Dashboard', '', newBatchButton())}
    ${serviceStrip()}
    <div class="stats">
      ${stat(sum(backlog().map((k) => k[1])), 'items to review', 'queue')}
      ${stat(fmt(sum(SOURCES.map((s) => s.images))), `images from ${SOURCES.length} sources`, 'sources')}
      ${stat(fmt(sum(SOURCES.map((s) => s.pairs))), 'English pairs', 'sources')}
      ${stat(`${batchState() === 'RELEASED' ? 1 : 0} / ${batchRuns().length}`, 'batches released', 'report')}
    </div>
    <section><div class="head"><h2>Runs</h2><span class="small muted">Updated ${READ.at}</span>${refreshButton('sm')}</div>${table(['Run', 'State', 'Input', 'Result', ['Open reviews', 'num'], 'Started'], runRows(), { cls: 'runs', id: 'runs-body' })}</section>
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
  mount: paintRun,
  unmount() { Object.assign(runsState(), { cursor: null, playing: false }); edaState().find = ''; },
  opened: () => runById(runsState().sel)?.id,
  close() { Object.assign(runsState(), { sel: null, cursor: null, playing: false }); }
};
