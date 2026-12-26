const SERVICE_TIMEOUT = 3000;
const HEALTH = { state: '', at: '', ms: 0, busy: false };
ACTIONS.health_check = async () => {
  const start = performance.now();
  HEALTH.busy = true;
  try {
    const response = await fetch(`${SERVER}/health`, { cache: 'no-store', signal: AbortSignal.timeout(SERVICE_TIMEOUT) });
    HEALTH.state = response.ok ? 'UP' : 'DOWN';
  } catch (_) {
    HEALTH.state = 'DOWN';
  }
  Object.assign(HEALTH, { ms: Math.round(performance.now() - start), at: now().slice(0, 5), busy: false });
  if (route() === 'dashboard' && !pipeline.runId) render();
};
function serviceStrip() {
  const { state, at, ms, busy } = HEALTH, checking = busy || !state;
  return `<section><div class="head"><h2>Services</h2><span class="small muted">${at ? `Updated ${at}` : ''}</span>${refreshButton('sm', 'health_check', busy)}</div>
    <ul class="services"><li data-s="${state}"><span class="small">Pipeline API</span>${checking ? '<span class="state"><span class="st run"></span>Checking</span>' : status(state)}<span class="small muted">${checking ? '' : state === 'UP' ? `${ms} ms` : `No answer from ${SERVER}`}</span></li></ul></section>`;
}
function renderHistory() {
  const rows = pipeline.runs.map(run => `<tr>
    <td><button class="linkbtn" data-act="pipeline_open" data-id="${esc(run.run_id)}">${esc(run.run_id)}</button></td>
    <td>${esc(run.mode.replace('_', ' '))}</td><td>${status(run.status.toUpperCase())}</td>
    <td>${fmt(run.total_pairs)}</td><td>${fmt(run.translated)}</td><td>${fmt(run.validated)}</td></tr>`).join('');
  return `${head('Dashboard', 'Import Curated English data and select pairs before starting a run.',
    '<div class="row"><button class="btn" data-go="sources">Sources</button><button class="btn" data-go="dryrun">Dry run</button>' + newBatchButton() + '</div>')}
    ${serviceStrip()}
    <section><div class="head"><h2>Run history</h2>${refreshButton('sm', 'pipeline_refresh', !!pipeline.pending)}</div>
    ${pipeline.notice()}
    ${table(['Run', 'Mode', 'Status', 'Pairs', 'Translated', 'Validated'], rows,
      { empty: pipeline.pending || pipeline.error ? 'History unavailable' : 'No runs yet' })}</section>`;
}

function renderVerdict(pair) {
  const flags = pair.rule_flags.map(flag =>
    `<li>${esc(flag.field)} · ${esc(flag.rule)} · ${esc(flag.details.join(', '))}</li>`).join('');
  const votes = pair.judge_votes.map(vote =>
    `<li>${esc(vote.role)} · ${esc(vote.vote ?? vote.status)} · ${esc(vote.reason ?? vote.error)}</li>`).join('');
  return `<details><summary>View verdict</summary>
    <p><strong>English</strong><br>${esc(pair.question_english)}<br>${esc(pair.answer_english)}</p>
    <p><strong>Vietnamese</strong><br>${esc(pair.question_vietnamese)}<br>${esc(pair.answer_vietnamese)}</p>
    <p>Attempt ${pair.attempt}${pair.judges_skipped ? ' · Judges skipped' : ''}</p>
    ${flags || votes ? `<ul>${flags}${votes}</ul>` : ''}
    ${pair.validation_feedback ? `<p>${esc(pair.validation_feedback)}</p>` : ''}
    </details>`;
}

function renderRun() {
  const run = pipeline.run;
  const back = '<button class="btn" data-act="close">Run history</button>';
  const refresh = refreshButton('sm', 'pipeline_refresh', !!pipeline.pending);
  const heading = head(esc(pipeline.runId), '', `<div class="row">${back}${refresh}</div>`);
  if (!run) return heading + pipeline.notice();
  const running = run.status === 'running';
  const action = running ? 'cancel' : 'resume';
  const counts = Object.entries(run.counts_by_status).map(([label, n]) => `<span>${esc(label)} · ${fmt(n)}</span>`).join('');
  const pairs = pipeline.verdicts?.map(pair => `<tr>
    <td>${esc(pair.pair_id)}</td><td>${esc(pair.status)}</td><td>${esc(pair.route)}</td>
    <td>${renderVerdict(pair)}</td></tr>`).join('');
  return `<div class="pipeline-run">${heading}${pipeline.notice()}
    ${card('Progress', `<div class="row" role="status">${status(run.status.toUpperCase())}
      <span>Translated ${fmt(run.translated)} / ${fmt(run.total_pairs)}</span>
      <span>Validated ${fmt(run.validated)} / ${fmt(run.total_pairs)}</span></div>
      <p>${esc(run.mode.replace('_', ' '))} · Policy ${esc(run.policy_version ?? 'None')}</p>
      <div class="row">${counts}</div>${run.error ? `<p role="alert">${esc(run.error)}</p>` : ''}`,
      run.status === 'completed' ? '' : `<button class="btn" data-act="pipeline_control" data-id="${action}" ${pipeline.pending ? 'disabled' : ''}>${running ? 'Cancel' : 'Resume'}</button>`)}
    ${pipeline.verdicts ? card('Pair verdicts', table(['Pair', 'Status', 'Route', 'Details'], pairs, { empty: 'No verdicts recorded' })) : ''}</div>`;
}

ACTIONS.pipeline_open = el => { pipeline.runId = el.dataset.id; pipeline.loadRuns(); };
ACTIONS.pipeline_refresh = () => pipeline.loadRuns();
ACTIONS.pipeline_control = el => pipeline.loadRuns(el.dataset.id);

SCREENS.dashboard = {
  title: 'Dashboard',
  render() { return pipeline.runId ? renderRun() : renderHistory(); },
  mount(page, first) {
    if (!first) return;
    ACTIONS.health_check();
    pipeline.loadRuns();
  },
  unmount() { pipeline.stop(); },
  opened: () => pipeline.runId,
  close() {
    pipeline.runId = null;
    if (route() === 'dashboard') pipeline.loadRuns();
  }
};
