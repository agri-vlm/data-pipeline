// ================= Dashboard: the whole project. A run or a batch shows only after the reader opens it =================
function runRows() {
  return RUNS.map((r) => `<tr data-act="run_open" data-id="${r.id}">
    <td><button class="linkbtn" data-act="run_open" data-id="${r.id}">${esc(r.name)}</button><div class="small muted">${r.id}</div></td>
    <td>${status(r.state)}</td><td>${figures(r.size)}</td><td>${runResult(r)}</td><td class="num"><b>${openReview(r).length}</b></td><td class="muted">${esc(r.when)}, ${r.startAt}</td></tr>`).join('');
}
function overview() {
  const stat = (value, label, to) => `<a class="stat" href="#/${to}"><b>${value}</b><span>${label}</span></a>`;
  const body = `
    ${head('Dashboard')}
    <div class="stats">
      ${stat(sum(backlog().map((k) => k[1])), 'items to review', 'queue')}
      ${stat(fmt(sum(SOURCES.map((s) => s.images))), `images from ${SOURCES.length} sources`, 'sources')}
      ${stat(fmt(sum(SOURCES.map((s) => s.pairs))), 'English pairs', 'sources')}
      ${stat(`${batchState() === 'RELEASED' ? 1 : 0} / 1`, 'batches released', 'report')}
    </div>
    <section><div class="head"><h2>Runs</h2><span class="small muted">Read ${READ.at}</span>${refreshButton('sm')}</div>${table(['Run', 'State', 'Input', 'Result', ['Open reviews', 'num'], 'Started'], runRows(), { cls: 'runs', id: 'runs-body' })}</section>
    ${edaSection(false)}
    ${endpointList([['GET', `${API}/runs`, 'Runs'], ['GET', `${API}/sources/stats`, 'Class counts of the source images']])}`;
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
