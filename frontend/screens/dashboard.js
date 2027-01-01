const SERVICE_TIMEOUT = 3000;
const HEALTH = { state: '', at: '', ms: 0, busy: false, models: [] };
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
  const update = () => { if (route() === 'dashboard' && !pipeline.runId) render(); };
  update();
  // The API asks the provider about each model, so this answer comes later than the health check.
  HEALTH.models = HEALTH.state === 'UP' ? await pipeline.request('/pipeline/models').catch(() => []) : [];
  update();
};
const BILLING_URL = 'https://platform.openai.com/settings/organization/billing/overview';
// The provider does not report the credit that is left. The newest run that used a model tells if the provider refused a call.
function renderModel({ model, roles, status: state, error }) {
  const run = pipeline.runs.find(item => item.usage?.some(usage => usage.model === model));
  const refused = run?.usage.find(usage => usage.model === model).quota_error;
  const word = !refused ? state.replace('_', ' ') : /credit|insufficient_quota/.test(refused) ? 'no credit' : 'limit reached';
  const detail = refused ? `The provider refused a call in ${runName(run)}: ${refused}.` :
    error ? `The provider did not confirm the model: ${error}.` : `Used for ${roles.map(role => role.replaceAll('_', ' ')).join(', ')}.`;
  return `<div class="row"><b>${esc(model)}</b>${status(word.toUpperCase())}<span class="small muted">${esc(detail)}</span></div>`;
}
// A total needs the cost of every model, so one unknown price hides it.
function readUsage(run) {
  if (!run.usage?.length) return null;
  const costs = run.usage.map(usage => usage.cost_usd);
  return { tokens: sum(run.usage.map(usage => usage.input_tokens + usage.output_tokens)), cost: costs.includes(null) ? null : sum(costs) };
}
const usd = n => '$' + n.toFixed(n < 1 ? 4 : 2);
function serviceStrip() {
  const { state, at, ms, busy } = HEALTH, checking = busy || !state;
  const detail = checking ? 'Checking the API' : state === 'UP' ? `The API answered in ${ms} ms at ${at}.` : `${SERVER} did not answer at ${at}.`;
  return `<section class="services" aria-label="Services" role="status"><div class="row"><b>Pipeline API</b>${state ? status(state) : ''}
    <span class="small muted">${detail}</span><button class="linkbtn small" data-act="health_check" ${busy ? 'disabled' : ''}>Check again</button></div>
    ${HEALTH.models.map(renderModel).join('')}</section>`;
}
const toneOf = state => 't-' + (STATE_TAG[state.toUpperCase()] || 'mute');
const modeName = run => run.mode === 'production' ? 'Production' : 'Trial run';
// People read the name of a file and the start of a run. The full ID stays in the tooltip.
function sourceName(id) {
  if (!id) return 'Unknown source';
  const name = pipeline.datasets.find(d => d.dataset_id === id)?.name;
  if (!name) return `Unnamed ${id.slice(0, 6)}`;
  return pipeline.datasets.filter(d => d.name === name).length > 1 ? `${name} (${id.slice(0, 4)})` : name;
}
const runStart = run => run.started_at ? new Date(run.started_at).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '';
const describeRun = run => [modeName(run), run.delivery === 'batch' ? 'Batch delivery' : '', runStart(run)].filter(Boolean).join(', ');
// The delivery of a run stays visible in the history, next to its type.
const deliveryTag = run => run.delivery === 'batch' ? ' <span class="tag t-info">Batch</span>' : '';
const isNamed = run => !/^run_[0-9a-f-]{36}$/.test(run.run_id);
// An automatic ID shows as a number. The API lists the newest run first, so the oldest run is number 1.
const runName = run => isNamed(run) ? run.run_id : `Run ${fmt(pipeline.runs.length - pipeline.runs.findIndex(item => item.run_id === run.run_id))}`;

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

// Each source is a button that limits the run history and the sample distribution to it.
function renderSources(sources) {
  const total = sum(sources.map(source => source.samples)), { source: selected } = edaState();
  const parts = sources.slice(0, SOURCE_SLOTS).map(({ id, samples, colour }) => [sourceName(id), samples, colour]);
  parts.push(['Other sources', sum(sources.slice(SOURCE_SLOTS).map(source => source.samples)), '--faint']);
  const rows = [...sources].sort((a, b) => b.samples - a.samples).map(({ id, colour, batches, samples }) =>
    `<li><button class="key" data-act="trace_source" data-id="${esc(id)}" aria-pressed="${id === selected}" title="${esc(id)}">
      <i class="sw" style="background:var(${colour})"></i><span>${esc(sourceName(id))}<small>${fmt(batches)} ${batches === 1 ? 'batch' : 'batches'}</small></span>
      <b>${total ? pct(samples, total, 0) : ''}</b></button></li>`).join('');
  return `${total ? donut(parts, 'validated') : noData('No validated samples yet')}<ul class="keys">${rows}</ul>`;
}

// The pipeline gives these verdicts. A reviewer can add others.
const VERDICTS = { pass: 0, repair: 0, pending: 0 };
const VERDICT_COLOURS = { pass: '--s-pass', repair: '--s-repair', pending: '--s-pending', accepted: '--s-accepted', rejected: '--s-rejected' };
function countVerdicts() {
  const verdicts = { ...VERDICTS };
  pipeline.runs.forEach(run => Object.entries(run.counts_by_status).forEach(([key, n]) => { verdicts[key] = (verdicts[key] || 0) + n; }));
  return verdicts;
}

function renderOverview() {
  const { runs } = pipeline;
  const samples = sum(runs.map(run => run.validated));
  const costs = runs.map(run => readUsage(run)?.cost).filter(cost => cost != null);
  const passed = countVerdicts().pass;
  const count = (key, value) => runs.filter(run => run[key] === value).length;
  // Every state has its place, also at zero, so a failed run always shows in the same spot.
  const states = ['running', 'completed', 'failed', 'cancelled']
    .map(state => `<span class="row tight" ${count('status', state) ? '' : 'data-zero'}>${status(state.toUpperCase())}<b>${fmt(count('status', state))}</b></span>`).join('');
  const stat = (label, value, note) => `<div class="stat"><span>${label}</span><b>${value}</b><span class="small">${note}</span></div>`;
  return `<section><div class="head"><h2>Overview</h2><div class="row" role="status"><span class="small muted">Batch status</span>${states}</div></div>
    <div class="stats">
      ${stat('Batches', fmt(runs.length), `${fmt(count('mode', 'production'))} production, ${fmt(count('mode', 'dry_run'))} trial`)}
      ${stat('Samples validated', fmt(samples), `of ${fmt(sum(runs.map(run => run.total_pairs)))} selected`)}
      ${stat('Pass rate', samples ? pct(passed, samples) : 'No data', `${fmt(passed)} passed`)}
      ${stat('Estimated cost', costs.length ? usd(sum(costs)) : 'No data', `${fmt(costs.length)} of ${fmt(runs.length)} batches. <a href="${BILLING_URL}" target="_blank" rel="noreferrer">OpenAI billing</a>`)}
    </div></section>`;
}

// The right pane of the dashboard: charts of the batches, then facts about the filtered samples.
function renderStatistics() {
  const sources = summarizeSources();
  const samples = sum(pipeline.runs.map(run => run.validated));
  const verdicts = countVerdicts();
  const mix = Object.entries(VERDICT_COLOURS).filter(([key]) => key in verdicts).map(([key, colour]) => [key, verdicts[key], colour]);
  const part = (title, body) => `<section><h3>${title}</h3>${body}</section>`;
  return `<div class="statistics">
      ${part('Samples by source', renderSources(sources))}
      ${part('Pair verdicts', `${samples ? donut(mix, 'pairs') : ''}<ul class="keys">${mix.map(([key, n, colour]) =>
        `<li class="key" ${n ? '' : 'data-zero'}><i class="sw" style="background:var(${colour})"></i><span>${sentence(key)}</span><b>${fmt(n)}</b></li>`).join('')}</ul>`)}
      ${pipeline.datasets.length ? edaSide(sourceView()) : ''}
    </div>`;
}

// The bar has the colours of the verdict chart. Its grey part is the pairs without a verdict.
function renderResult({ counts_by_status: counts, validated, total_pairs: total }) {
  const left = total - validated;
  const parts = [...Object.entries(VERDICT_COLOURS).map(([key, colour]) => [key, counts[key] || 0, colour]), ['not validated', left, '--line']];
  const bar = parts.filter(([, n]) => n).map(([label, n, colour]) => `<span title="${fmt(n)} ${label}" style="flex:${n};background:var(${colour})"></span>`).join('');
  return `<span class="res"><span class="bar thin" aria-hidden="true">${bar}</span>
    <span class="figs"><span>${validated ? `<b>${fmt(counts.pass || 0)} / ${fmt(validated)}</b> passed` : 'No verdicts yet'}</span>${left ? `<span class="muted">${fmt(left)} left</span>` : ''}</span></span>`;
}

function renderCost(run) {
  const usage = readUsage(run);
  return usage ? `<span title="${fmt(usage.tokens)} tokens">${usage.cost === null ? 'No price' : usd(usage.cost)}</span>` : '';
}

function renderHistory() {
  const { source } = edaState();
  const rows = pipeline.runs.filter(run => !source || run.dataset_id === source).map(run => `<tr>
    <td class="id"><a href="#/dashboard?run=${encodeURIComponent(run.run_id)}" title="${esc(run.run_id)}">${esc(runName(run))}</a></td>
    <td class="one-line">${modeName(run)}${deliveryTag(run)}</td><td class="one-line">${runStart(run)}</td><td>${status(run.status.toUpperCase())}</td>
    <td class="id" title="${esc(run.dataset_id)}">${esc(sourceName(run.dataset_id))}</td>
    <td>${renderResult(run)}</td><td class="num">${renderCost(run)}</td></tr>`).join('');
  const list = `${serviceStrip()}${head('Dashboard', '',
    '<div class="row"><button class="btn" data-go="sources">Sources</button><button class="btn" data-go="dryrun">Trial run</button>' + newBatchButton() + '</div>')}
    ${renderOverview()}
    <section><div class="head"><h2>Run history</h2>${source ? `<span class="muted">Only ${esc(sourceName(source))}</span><button class="linkbtn" data-act="trace_source" data-id="${esc(source)}">Show all sources</button>` : ''}${refreshButton('sm', 'pipeline_refresh', !!pipeline.pending)}</div>
    ${pipeline.notice()}
    ${table(['Run', 'Type', 'Started', 'Status', 'Source', 'Result', ['Cost', 'num']], rows,
      { empty: pipeline.pending || pipeline.error ? 'History unavailable' : 'No runs yet' })}</section>
    ${pipeline.datasets.length ? edaSection(false) : ''}`;
  return pane('Dashboard', list) + (pipeline.runs.length || pipeline.datasets.length ? pane('Statistics', renderStatistics(), '', 'p-side') : '');
}

function renderRunProgress(run) {
  const { translated, validated, total_pairs: total, processing_size: size } = run;
  const running = run.status === 'running';
  const phase = translated > validated ? 'Validating' : 'Translating';
  const chunk = size && validated < total ? `chunk ${fmt(Math.floor(validated / size) + 1)} of ${fmt(Math.ceil(total / size))}` : '';
  const activity = validated === total ? '' : running ? `${phase} ${chunk}` :
    `The run ${run.status === 'failed' ? 'failed' : 'stopped'}. Pairs to validate: ${fmt(total - validated)}.`;
  const track = (label, count, kind) => `<div class="run-track ${kind}">
    <span>${label} <b>${fmt(count)} / ${fmt(total)}</b></span>
    <div class="run-meter" role="progressbar" aria-label="${label}" aria-valuemin="0" aria-valuemax="${total}"
      aria-valuenow="${count}" style="--parts:${Math.min(60, total)}"><i style="width:${100 * count / total}%"></i></div></div>`;
  // A batch run waits on the provider between chunks. Say so, so the wait is not read as a hang.
  const batches = run.pending_batches;
  const pending = batches ? `<p class="run-meta" role="status">Waiting on the provider Batch API: <b>${fmt(batches.count)}</b> pending ${batches.count === 1 ? 'batch' : 'batches'}${batches.phase ? ` (${esc(batches.phase.replaceAll('_', ' '))})` : ''}.${batches.oldest_created_at ? ` Oldest submitted ${esc(runStart({ started_at: batches.oldest_created_at }))}.` : ''} The run waits for the provider. It is not hung.</p>` : '';
  return `<section class="run-progress" data-phase="${running ? phase : ''}">
    <div class="row" role="status">${status(run.status.toUpperCase())}<span class="muted">${activity}</span>
      <strong>${Math.floor(100 * validated / total)}%</strong></div>
    ${track('Translated', translated, 'gen')}${track('Validated', validated, 'val')}
    ${pending}
    ${run.usage?.length ? `<ul class="run-usage">${run.usage.map(usage => `<li><b>${esc(usage.model)}</b>
      <span>${fmt(usage.input_tokens)} input tokens, ${fmt(usage.output_tokens)} output tokens</span>
      <span>${usage.cost_usd === null ? 'No price in the configuration' : `Estimated cost ${usd(usage.cost_usd)}${run.delivery === 'batch' ? ' at the batch rate' : ''}`}</span></li>`).join('')}</ul>` : ''}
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

function renderPairInspector({ pair, number }) {
  const text = (label, language) => `<section class="run-qa" lang="${language === 'english' ? 'en' : 'vi'}">
    <h3>${label}</h3><b>${esc(pair['question_' + language])}</b><p>${esc(pair['answer_' + language])}</p></section>`;
  const flags = pair.rule_flags.map(flag =>
    `<p><b>${esc(flag.rule)}</b> in ${esc(flag.field)}: ${esc(flag.details.join(', '))}</p>`).join('');
  return `<section class="run-inspector">
    <div class="row"><h2 title="${esc(pair.pair_id)}">Pair ${number}</h2>${status(pair.status.toUpperCase())}</div>
    ${pair.attempt > 1 ? '<div class="run-meta">Translated again after a repair request</div>' : ''}
    ${text('English', 'english')}${text('Vietnamese', 'vietnamese')}
    ${flags ? `<section class="run-flags"><h3>Rule flags</h3>${flags}</section>` : ''}
    <section class="run-judges"><h3>Judge votes</h3>${pair.judges_skipped ? '<p>The judges did not vote on this pair.</p>' :
      `<ul>${pair.judge_votes.map(renderJudge).join('')}</ul>`}</section>
    ${pair.validation_feedback ? `<section class="run-flags"><h3>Feedback</h3><p>${esc(pair.validation_feedback)}</p></section>` : ''}
  </section>`;
}

// The pair on screen: the selected one while the filter shows it, otherwise the latest.
function listPairs() {
  const entries = pipeline.verdicts.map((pair, index) => ({ pair, number: fmt(index + 1) }))
    .filter(({ pair }) => !pipeline.filter || pipeline.filter === pair.status).reverse();
  return { entries, current: entries.find(({ pair }) => pair.pair_id === pipeline.pairId) || entries[0] };
}

function renderPairActivity(run) {
  // A chunk that fails has verdicts that the run summary does not count.
  const counts = { ...VERDICTS };
  for (const { status } of pipeline.verdicts) counts[status] = (counts[status] || 0) + 1;
  const filter = (key, label, count) => `<button data-act="run_filter" class="chip" data-key="${esc(key)}"
    aria-pressed="${key === pipeline.filter}">${esc(label)} <b>${fmt(count)}</b></button>`;
  const filters = filter('', 'All', pipeline.verdicts.length) +
    Object.entries(counts).map(([key, n]) => filter(key, key, n)).join('');
  const { entries, current } = listPairs();
  const rows = entries.map(({ pair, number }) => `<button class="run-entry ${toneOf(pair.status)}" data-act="inspect_pair" data-id="${esc(pair.pair_id)}"
        aria-pressed="${pair === current.pair}">
      <span class="entry-branch" aria-hidden="true"></span>
      <span class="entry-number" title="${esc(pair.pair_id)}">${number}</span>
      <span class="entry-text"><span>${esc(pair.question_english)}</span>
        <small>${esc(sentence([pair.labels.crop, pair.labels.disease].filter(Boolean).join(', ')))}</small></span>
      ${status(pair.status.toUpperCase())}
    </button>`).join('');
  const empty = pipeline.filter ? 'No pairs match this filter.' :
    run.status === 'running' ? 'The first verdict is not available yet.' : 'This run has no verdicts.';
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
  // A failed batch run can still hold pending provider batches, so it offers both actions.
  const orphaned = run?.status === 'failed' && run?.delivery === 'batch';
  const control = run && run.status !== 'completed' ?
    `<button class="btn primary" data-act="pipeline_control" data-id="${running ? 'cancel' : 'resume'}" ${pipeline.pending ? 'disabled' : ''}>${running ? 'Cancel' : 'Resume'}</button>` +
    (orphaned ? `<button class="btn" data-act="pipeline_control" data-id="cancel" title="Cancel the pending provider batches. Completed results are kept." ${pipeline.pending ? 'disabled' : ''}>Cancel batches</button>` : '')
    : '';
  const title = run ? runName(run) : 'Run';
  const policy = run?.policy_version ? ', policy ' + esc(run.policy_version) : '';
  const promptLinks = pipeline.runLinks
    ? `, <a href="#/prompts?kind=translation&version=${pipeline.runLinks.translation.version}">Translation v${pipeline.runLinks.translation.version}</a>` +
      `, <a href="#/prompts?kind=validation&version=${pipeline.runLinks.validation.version}">Validation v${pipeline.runLinks.validation.version}</a>`
    : '';
  if (run && pipeline.runId && !pipeline.runLinks && !pipeline.runLinksPending && run.validated > (pipeline.runLinksAttemptedValidated ?? -1)) {
    pipeline.runLinksAttemptedValidated = run.validated;
    loadRunPromptLinks(pipeline.runId);
  }
  const pendingCount = run?.counts_by_status?.pending || 0;
  const reviewLink = `<a class="btn" href="#/queue?run=${encodeURIComponent(pipeline.runId)}&kind=qa_validation"><i class="ph ph-tray"></i>Review queue${pendingCount ? ` (${fmt(pendingCount)})` : ''}</a>`;
  const actions = `<div class="row"><a class="btn" href="#/dashboard">Run history</a>${reviewLink}${refreshButton('sm', 'pipeline_refresh', !!pipeline.pending)}${control}</div>`;
  const list = `<div class="pipeline-run">
    ${head(`<span title="${esc(pipeline.runId)}">${esc(title)}</span>`, run ? describeRun(run) + policy + promptLinks : esc(pipeline.runId), actions)}
    ${pipeline.pending || pipeline.error ? pipeline.notice() : ''}
    ${run ? renderRunProgress(run) + renderPairActivity(run) : ''}
  </div>`;
  const current = run && listPairs().current;
  // The pair names the right pane, so a new pair starts at the top of the pane.
  return pane(title, list) + (current ? pane(`Pair ${current.number}`, `<div class="pipeline-run">${renderPairInspector(current)}</div>`) : '');
}

ACTIONS.trace_source = el => { const state = edaState(); Object.assign(state, { source: state.source === el.dataset.id ? '' : el.dataset.id, find: '' }); };
ACTIONS.pipeline_refresh = () => {
  pipeline.loadRuns();
  if (pipeline.runId && !pipeline.runLinks) loadRunPromptLinks(pipeline.runId);
};
ACTIONS.pipeline_control = el => pipeline.loadRuns(el.dataset.id);
ACTIONS.run_filter = el => { pipeline.filter = el.dataset.key; pipeline.pairId = ''; };
ACTIONS.follow_run = () => { pipeline.pairId = ''; };

// The prompt versions of the open run, linked to the prompts screen.
async function loadRunPromptLinks(runId) {
  if (pipeline.runLinksPending) return;
  pipeline.runLinksPending = true;
  try {
    const response = await fetch(`${SERVER}${API}/prompts/runs/${encodeURIComponent(runId)}`, { cache: 'no-store' });
    if (!response.ok) return;
    const links = await response.json();
    if (pipeline.runId !== runId) return;
    pipeline.runLinks = links;
    if (route() === 'dashboard') render();
  } catch (_) { /* A run without recorded prompts keeps no links. */ } finally {
    pipeline.runLinksPending = false;
  }
}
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
      pipeline.runLinks = null;
      pipeline.runLinksPending = false;
      pipeline.runLinksAttemptedValidated = -1;
      if (id) loadRunPromptLinks(id);
      if (!id) ACTIONS.health_check();
      pipeline.loadRuns();
    }
  },
  unmount() {
    pipeline.stop();
    pipeline.runLinks = null;
    pipeline.runLinksPending = false;
    pipeline.runLinksAttemptedValidated = -1;
    edaState().find = '';
  },
  opened: () => pipeline.runId && (pipeline.run ? runName(pipeline.run) : 'Run'),
  close() { go('dashboard'); }
};
