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
  const detail = checking ? 'Checking the API' : state === 'UP' ? `The API answered in ${ms} ms at ${at}.` : `${SERVER} did not answer at ${at}.`;
  return `<section class="services" aria-label="Services" role="status"><b>Pipeline API</b>${state ? status(state) : ''}
    <span class="small muted">${detail}</span><button class="linkbtn small" data-act="health_check" ${busy ? 'disabled' : ''}>Check again</button></section>`;
}
const toneOf = state => 't-' + (STATE_TAG[state.toUpperCase()] || 'mute');
const modeName = run => run.mode === 'production' ? 'Production' : 'Dry run';
const shortSource = id => id ? id.slice(0, 8) : 'Unknown';

// A source keeps its colour in every chart because the slot follows the sorted ID, not the rank.
const SOURCE_SLOTS = 5;
function summarizeSources() {
  const ids = new Set([...pipeline.datasets, ...pipeline.runs].map(item => item.dataset_id));
  return [...ids].sort().map((id, i) => {
    const runs = pipeline.runs.filter(run => run.dataset_id === id);
    return {
      id, colour: i < SOURCE_SLOTS ? `--src-${i + 1}` : '--faint', batches: runs.length,
      samples: sum(runs.map(run => run.validated)), dataset: pipeline.datasets.find(d => d.dataset_id === id)
    };
  });
}

function renderSourceBatches(sources) {
  const most = Math.max(1, ...sources.map(source => source.batches));
  return `<ul class="src-bars">${[...sources].sort((a, b) => b.batches - a.batches).map(({ id, colour, batches, dataset }) =>
    `<li title="${esc(id)}"><span><b>${esc(shortSource(id))}</b>${dataset ? `<small>${fmt(dataset.eligible_pairs)} pairs from ${fmt(dataset.crops.length)} ${dataset.crops.length === 1 ? 'crop' : 'crops'}</small>` : ''}</span>
      <span class="src-track"><i style="width:${100 * batches / most}%;background:var(${colour})"></i></span><b>${fmt(batches)}</b></li>`).join('')}</ul>`;
}

function renderContribution(sources, total) {
  const parts = sources.slice(0, SOURCE_SLOTS).filter(source => source.samples)
    .map(({ id, samples, colour }) => [shortSource(id), samples, colour]);
  const other = sum(sources.slice(SOURCE_SLOTS).map(source => source.samples));
  if (other) parts.push(['Other sources', other, '--faint']);
  return ratio(parts.map(([name, n, colour]) => [`${esc(name)} (${pct(n, total, 0)})`, n, colour]));
}

// The pipeline gives these verdicts. A reviewer can add others.
const VERDICTS = { pass: 0, repair: 0, pending: 0 };
function countVerdicts() {
  const verdicts = { ...VERDICTS };
  pipeline.runs.forEach(run => Object.entries(run.counts_by_status).forEach(([key, n]) => { verdicts[key] = (verdicts[key] || 0) + n; }));
  return verdicts;
}

function renderOverview() {
  const { runs } = pipeline;
  const sources = summarizeSources();
  const samples = sum(runs.map(run => run.validated));
  const passed = countVerdicts().pass;
  const count = (key, value) => runs.filter(run => run[key] === value).length;
  // Every state has its place, also at zero, so a failed run always shows in the same spot.
  const states = ['running', 'completed', 'failed', 'cancelled']
    .map(state => `<span class="row tight" ${count('status', state) ? '' : 'data-zero'}>${status(state.toUpperCase())}<b>${fmt(count('status', state))}</b></span>`).join('');
  const stat = (label, value, note) => `<div class="stat"><span>${label}</span><b>${value}</b><span class="small">${note}</span></div>`;
  return `<section><div class="head"><h2>Overview</h2><div class="row" role="status">${states}</div></div>
    <div class="stats">
      ${stat('Batches', fmt(runs.length), `${fmt(count('mode', 'production'))} production, ${fmt(count('mode', 'dry_run'))} dry run`)}
      ${stat('Sources', fmt(sources.length), `${fmt(sources.filter(source => source.batches).length)} used in batches`)}
      ${stat('Samples validated', fmt(samples), `of ${fmt(sum(runs.map(run => run.total_pairs)))} selected`)}
      ${stat('Pass rate', samples ? pct(passed, samples) : 'No data', `${fmt(passed)} passed`)}
    </div></section>`;
}

// The right pane of the dashboard: charts of the batches, then facts about the filtered samples.
function renderBreakdown() {
  const sources = summarizeSources();
  const samples = sum(pipeline.runs.map(run => run.validated));
  const verdicts = countVerdicts();
  const colours = { pass: '--s-pass', repair: '--s-repair', pending: '--s-pending', accepted: '--s-accepted', rejected: '--s-rejected' };
  const mix = Object.keys(colours).filter(key => key in verdicts).map(key => [key, verdicts[key], colours[key]]);
  const part = (title, body) => `<section><h3>${title}</h3>${body}</section>`;
  return `<div class="breakdown">
      ${part('Batches by source', renderSourceBatches(sources))}
      ${part('Sample contribution', (samples ? renderContribution(sources, samples) : noData('No validated samples yet')) + '<p class="hint">This chart shows the validated samples from each source. Each batch counts a pair one time.</p>')}
      ${part('Verdicts', ratio(mix))}
      ${pipeline.datasets.length ? edaSide(sourceView()) : ''}
    </div>`;
}

function renderHistory() {
  const rows = pipeline.runs.map(run => `<tr>
    <td class="id"><a href="#/dashboard?run=${encodeURIComponent(run.run_id)}" title="${esc(run.run_id)}">${esc(run.run_id)}</a></td><td>${status(run.status.toUpperCase())}</td>
    <td class="one-line" title="${esc(run.dataset_id)}">${esc(shortSource(run.dataset_id))}</td>
    <td class="one-line">${modeName(run)}</td>
    <td>${progress(run.validated, run.total_pairs, 'pairs', '--blue')}</td></tr>`).join('');
  const list = `${serviceStrip()}${head('Dashboard', 'Open a run to see its translation and validation progress.',
    '<div class="row"><button class="btn" data-go="sources">Sources</button><button class="btn" data-go="dryrun">Dry run</button>' + newBatchButton() + '</div>')}
    ${renderOverview()}
    <section><div class="head"><h2>Run history</h2>${refreshButton('sm', 'pipeline_refresh', !!pipeline.pending)}</div>
    ${pipeline.notice()}
    ${table(['Run', 'Status', 'Source', 'Mode', 'Validated'], rows,
      { empty: pipeline.pending || pipeline.error ? 'History unavailable' : 'No runs yet' })}</section>
    ${pipeline.datasets.length ? edaSection(false) : ''}`;
  return pane('Dashboard', list) + (pipeline.runs.length || pipeline.datasets.length ? pane('Breakdown', renderBreakdown(), '', 'p-side') : '');
}

function renderRunProgress(run) {
  const { translated, validated, total_pairs: total, processing_size: size } = run;
  const running = run.status === 'running';
  const phase = translated > validated ? 'Validating' : 'Translating';
  const chunk = size && validated < total ? `chunk ${fmt(Math.floor(validated / size) + 1)} of ${fmt(Math.ceil(total / size))}` : '';
  const activity = validated === total ? 'All pairs are validated.' : running ? `${phase} ${chunk}` :
    `The run ${run.status === 'failed' ? 'failed' : 'stopped'}. Pairs to validate: ${fmt(total - validated)}.`;
  const track = (label, count, kind) => `<div class="run-track ${kind}">
    <span>${label} <b>${fmt(count)} / ${fmt(total)}</b></span>
    <div class="run-meter" role="progressbar" aria-label="${label}" aria-valuemin="0" aria-valuemax="${total}"
      aria-valuenow="${count}" style="--parts:${Math.min(60, total)}"><i style="width:${100 * count / total}%"></i></div></div>`;
  return `<section class="run-progress" data-phase="${running ? phase : ''}">
    <div class="row" role="status">${status(run.status.toUpperCase())}<span class="muted">${activity}</span>
      <strong>${Math.floor(100 * validated / total)}%</strong></div>
    ${track('Translated', translated, 'gen')}${track('Validated', validated, 'val')}
    ${run.error ? `<p role="alert">${esc(run.error)}</p>` : ''}
    </section>`;
}

function renderJudge(vote) {
  const result = vote.vote || vote.status;
  return `<li class="judge-branch ${toneOf(result)}">
    <div class="row"><b>${esc(vote.role)}</b><span class="muted">${esc(vote.model)}</span>
      ${status(result.toUpperCase())}</div>
    <p>${esc(vote.reason || vote.error)}</p>
    ${vote.correction ? `<p><b>Correction</b> ${esc(vote.correction)}</p>` : ''}</li>`;
}

function renderPairInspector(pair) {
  const text = (label, language) => `<section class="run-qa" lang="${language === 'english' ? 'en' : 'vi'}">
    <h3>${label}</h3><b>${esc(pair['question_' + language])}</b><p>${esc(pair['answer_' + language])}</p></section>`;
  const flags = pair.rule_flags.map(flag =>
    `<p><b>${esc(flag.rule)}</b> in ${esc(flag.field)}: ${esc(flag.details.join(', '))}</p>`).join('');
  return `<section class="run-inspector">
    <div class="row"><h2>Pair details</h2>${status(pair.status.toUpperCase())}</div>
    <div class="run-meta">${esc(pair.pair_id)}, attempt ${pair.attempt}, route ${esc(pair.route)}</div>
    ${text('English', 'english')}${text('Vietnamese', 'vietnamese')}
    ${flags ? `<section class="run-flags"><h3>Rule flags</h3>${flags}</section>` : ''}
    <section class="run-judges"><h3>Judge votes</h3>${pair.judges_skipped ? '<p>The judges did not vote on this pair.</p>' :
      `<ul>${pair.judge_votes.map(renderJudge).join('')}</ul>`}</section>
    ${pair.validation_feedback ? `<section class="run-flags"><h3>Feedback</h3><p>${esc(pair.validation_feedback)}</p></section>` : ''}
  </section>`;
}

// The pair on screen: the selected one while the filter shows it, otherwise the latest.
function listPairs() {
  const entries = pipeline.verdicts.map((pair, index) => ({ pair, index }))
    .filter(({ pair }) => !pipeline.filter || pipeline.filter === pair.status).reverse();
  return { entries, current: (entries.find(({ pair }) => pair.pair_id === pipeline.pairId) || entries[0])?.pair };
}

function renderPairActivity(run) {
  const counts = run.counts_by_status;
  const filter = (key, label, count) => `<button data-act="run_filter" class="chip" data-key="${esc(key)}"
    aria-pressed="${key === pipeline.filter}">${esc(label)} <b>${fmt(count)}</b></button>`;
  const filters = filter('', 'All', pipeline.verdicts.length) +
    Object.entries({ ...VERDICTS, ...counts }).map(([key, n]) => filter(key, key, n)).join('');
  const { entries, current } = listPairs();
  const rows = entries.map(({ pair, index }) => {
    const chunk = run.processing_size ? ` in chunk ${fmt(Math.floor(index / run.processing_size) + 1)}` : '';
    return `<button class="run-entry ${toneOf(pair.status)}" data-act="inspect_pair" data-id="${esc(pair.pair_id)}"
        aria-pressed="${pair === current}">
      <span class="entry-branch" aria-hidden="true"></span>
      <span class="entry-text"><span>${esc(pair.question_english)}</span>
        <small>Pair ${fmt(index + 1)}${chunk}, ${esc(pair.pair_id)}</small></span>
      ${status(pair.status.toUpperCase())}
    </button>`;
  }).join('');
  const empty = run.status === 'running' ? 'The first verdict is not available yet.' : 'This run has no verdicts.';
  return `<section class="run-activity" aria-label="Pair activity">
      <div class="row"><h2>Pair activity</h2><span class="run-meta">Latest first</span>
        ${pipeline.pairId && run.status === 'running' ? '<button class="linkbtn" data-act="follow_run">Follow latest</button>' : ''}</div>
      <div class="run-filters" role="group" aria-label="Filter by verdict">${filters}</div>
      <div class="run-feed">${rows || `<p class="muted">${empty}</p>`}</div>
    </section>`;
}

function renderRun() {
  const run = pipeline.run;
  const running = run?.status === 'running';
  const control = run && run.status !== 'completed' ?
    `<button class="btn primary" data-act="pipeline_control" data-id="${running ? 'cancel' : 'resume'}" ${pipeline.pending ? 'disabled' : ''}>${running ? 'Cancel' : 'Resume'}</button>` : '';
  const title = run ? modeName(run) : 'Run';
  const policy = run?.policy_version ? ', policy ' + esc(run.policy_version) : '';
  const actions = `<div class="row"><a class="btn" href="#/dashboard">Run history</a>${refreshButton('sm', 'pipeline_refresh', !!pipeline.pending)}${control}</div>`;
  const list = `<div class="pipeline-run">
    ${head(title, esc(pipeline.runId) + policy, actions)}
    ${pipeline.pending || pipeline.error ? pipeline.notice() : ''}
    ${run ? renderRunProgress(run) + renderPairActivity(run) : ''}
  </div>`;
  const current = run && listPairs().current;
  // The pair names the right pane, so a new pair starts at the top of the pane.
  return pane(title, list) + (current ? pane(current.pair_id, `<div class="pipeline-run">${renderPairInspector(current)}</div>`) : '');
}

ACTIONS.pipeline_refresh = () => pipeline.loadRuns();
ACTIONS.pipeline_control = el => pipeline.loadRuns(el.dataset.id);
ACTIONS.run_filter = el => { pipeline.filter = el.dataset.key; pipeline.pairId = ''; };
ACTIONS.follow_run = () => { pipeline.pairId = ''; };
ACTIONS.inspect_pair = el => {
  pipeline.pairId = el.dataset.id;
  if (matchMedia('(max-width: 900px)').matches) {
    requestAnimationFrame(() => document.querySelector('.run-inspector')?.scrollIntoView({ block: 'start' }));
  }
};

SCREENS.dashboard = {
  title: 'Dashboard',
  panes: true,
  render() { return pipeline.runId ? renderRun() : renderHistory(); },
  mount(page, first) {
    const id = new URLSearchParams(location.hash.split('?')[1]).get('run');
    if (first || id !== pipeline.runId) {
      pipeline.runId = id;
      if (!id) ACTIONS.health_check();
      pipeline.loadRuns();
    }
  },
  unmount() { pipeline.stop(); edaState().find = ''; },
  opened: () => pipeline.runId,
  close() { go('dashboard'); }
};
