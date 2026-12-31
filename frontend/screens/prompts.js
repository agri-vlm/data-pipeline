// Prompt versions, separated metrics and live production activation.
// The screen reads #/prompts?kind=...&version=... and refreshes the pipeline config after every mutation.

let promptsOverview = null;   // shared with the calibration screen
const prompts = {
  overview: null, detail: null, diff: null,
  kind: 'translation', version: null, from: '', to: '',
  content: '', note: '', busy: '', error: '', hashKey: null,
  detailToken: 0, diffToken: 0,
};

function promptsUrl(path) { return `${SERVER}${API}/prompts${path}`; }

async function promptsFetch(path, method = 'GET', body) {
  const options = { method, cache: 'no-store' };
  if (body !== undefined) {
    options.headers = { 'Content-Type': 'application/json' };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(promptsUrl(path), options);
  const result = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = result?.detail;
    const message = Array.isArray(detail) ? detail.map((item) => item.msg).join(' ') : detail || response.statusText;
    throw new Error(message);
  }
  return result;
}

function refreshPipelineConfig() {
  pipeline.request('/pipeline/config').then((config) => { pipeline.config = config; }).catch(() => {});
}

async function loadPrompts() {
  prompts.busy = 'Loading prompts';
  prompts.error = '';
  render();
  try {
    prompts.overview = await promptsFetch('');
    promptsOverview = prompts.overview;
    prompts.busy = '';
    if (!prompts.version) prompts.version = prompts.overview[prompts.kind].active_version;
    if (prompts.version) await loadPromptDetail(prompts.kind, prompts.version);
  } catch (error) {
    prompts.busy = '';
    prompts.error = error instanceof TypeError ? `The console cannot connect to the pipeline API at ${SERVER}.` : error.message;
  }
  if (route() === 'prompts') render();
}

async function loadPromptDetail(kind, version) {
  const token = ++prompts.detailToken;
  try {
    const detail = await promptsFetch(`/${kind}/${version}`);
    if (token !== prompts.detailToken || prompts.kind !== kind || prompts.version !== version) return;
    prompts.detail = detail;
    prompts.diff = null;
  } catch (error) {
    if (token !== prompts.detailToken || prompts.kind !== kind || prompts.version !== version) return;
    prompts.detail = null;
    prompts.error = error.message;
  }
  if (route() === 'prompts') render();
}

async function loadPromptDiff() {
  const kind = prompts.kind, from = prompts.from, to = prompts.to;
  const token = ++prompts.diffToken;
  if (!from || !to) { prompts.diff = null; return; }
  try {
    const diff = await promptsFetch(`/${kind}/diff?from_version=${from}&to_version=${to}`);
    if (token !== prompts.diffToken || prompts.kind !== kind || prompts.from !== from || prompts.to !== to) return;
    prompts.diff = diff;
    prompts.error = '';
  } catch (error) {
    if (token !== prompts.diffToken || prompts.kind !== kind || prompts.from !== from || prompts.to !== to) return;
    prompts.diff = null;
    prompts.error = error.message;
  }
  if (route() === 'prompts') render();
}

async function pickActive(version) {
  const kind = prompts.kind;
  prompts.busy = 'Activating the prompt';
  prompts.error = '';
  render();
  try {
    const body = {};
    body[`${kind}_version`] = version;
    prompts.overview = await promptsFetch('/active', 'PUT', body);
    promptsOverview = prompts.overview;
    if (prompts.kind === kind) prompts.version = version;
    refreshPipelineConfig();
    if (prompts.kind === kind) await loadPromptDetail(kind, version);
  } catch (error) {
    prompts.error = error.message;
  }
  prompts.busy = '';
  if (route() === 'prompts') render();
}

async function createVersion(activate) {
  const kind = prompts.kind;
  const content = prompts.content.trim();
  const note = prompts.note.trim() || null;
  if (!content) { prompts.error = 'Enter the prompt content first.'; render(); return; }
  prompts.busy = activate ? 'Creating and activating' : 'Creating the version';
  prompts.error = '';
  render();
  try {
    const created = await promptsFetch(`/${kind}`, 'POST', { content, note, activate });
    if (prompts.kind === kind) {
      prompts.content = '';
      prompts.note = '';
    }
    prompts.overview = await promptsFetch('');
    promptsOverview = prompts.overview;
    if (prompts.kind === kind) prompts.version = created.version;
    refreshPipelineConfig();
    if (prompts.kind === kind) await loadPromptDetail(kind, created.version);
  } catch (error) {
    prompts.error = error.message;
  }
  prompts.busy = '';
  if (route() === 'prompts') render();
}

async function switchProduction(path, label, body) {
  prompts.busy = label;
  prompts.error = '';
  render();
  try {
    prompts.overview = await promptsFetch(path, 'POST', body);
    promptsOverview = prompts.overview;
    refreshPipelineConfig();
    if (prompts.version) await loadPromptDetail(prompts.kind, prompts.version);
  } catch (error) {
    prompts.error = error.message;
  }
  prompts.busy = '';
  if (route() === 'prompts') render();
}

ACTIONS.prompts_tab = (el) => {
  if (prompts.busy) return;
  if (prompts.kind !== el.dataset.kind) {
    prompts.content = '';
    prompts.note = '';
  }
  prompts.kind = el.dataset.kind;
  prompts.version = prompts.overview ? prompts.overview[prompts.kind].active_version : null;
  prompts.detail = null;
  prompts.diff = null;
  prompts.from = prompts.to = '';
  prompts.error = '';
  if (prompts.version) loadPromptDetail(prompts.kind, prompts.version);
};
ACTIONS.prompts_open = (el) => {
  if (prompts.busy) return;
  prompts.version = Number(el.dataset.id);
  prompts.busy = 'Loading the version';
  render();
  loadPromptDetail(prompts.kind, prompts.version).finally(() => {
    prompts.busy = '';
    if (route() === 'prompts') render();
  });
};
ACTIONS.prompts_pick = (el) => pickActive(Number(el.dataset.id));
ACTIONS.prompts_create = () => createVersion(false);
ACTIONS.prompts_create_activate = () => createVersion(true);
ACTIONS.prompts_activate_production = (el) =>
  switchProduction('/production/activate', 'Activating production', { calibration_run_id: el.dataset.run });
ACTIONS.prompts_deactivate = () => switchProduction('/production/deactivate', 'Deactivating production', {});
ACTIONS.prompts_from = (el) => { prompts.from = el.value; loadPromptDiff(); };
ACTIONS.prompts_to = (el) => { prompts.to = el.value; loadPromptDiff(); };
ACTIONS.prompts_content = (el) => { prompts.content = el.value; };
ACTIONS.prompts_note = (el) => { prompts.note = el.value; };

// ---------- render ----------

const rateText = (rate) => (rate ? (rate.value === null ? `${rate.numerator}/${rate.denominator}` : `${rate.numerator}/${rate.denominator} (${(rate.value * 100).toFixed(1)}%)`) : '—');
const numText = (value) => (value === null || value === undefined ? '—' : Number(value).toFixed(3));
const costText = (value) => (value === null || value === undefined ? '—' : '$' + Number(value).toFixed(value < 1 ? 4 : 2));

function renderProductionStrip(production) {
  const strips = [];
  if (production.active) {
    const source = production.calibration_run_id
      ? `from calibration run ${esc(production.calibration_run_id)}`
      : 'from startup YAML';
    const deactivate = production.calibration_run_id
      ? `<button class="btn sm" data-act="prompts_deactivate" ${prompts.busy ? 'disabled' : ''}>Deactivate</button>`
      : '';
    strips.push(`<div class="cal-line">${tag('PRODUCTION')} <b>${esc(production.policy_version)}</b>
      <span class="muted">${source}. Switching a prompt or model turns production off.</span>${deactivate}</div>`);
  }
  if (production.ineligible_reason) {
    const prefix = production.active ? 'Pending console policy is ineligible' : 'Production is off';
    strips.push(`<div class="cal-line">${tag('YAML')} <span class="muted">${prefix}: ${esc(production.ineligible_reason)}</span>
      <button class="btn sm" data-act="prompts_deactivate" ${prompts.busy ? 'disabled' : ''}>Clear pending policy</button></div>`);
  }
  return strips.join('');
}

function renderVersionRows(family) {
  return family.versions.slice().reverse().map((version) => `
    <tr data-version="${version.version}" ${version.version === prompts.version ? 'class="selected"' : ''}>
      <td><b>v${version.version}</b></td>
      <td>${version.is_active ? tag('ACTIVE') : ''} ${version.is_production ? tag('PRODUCTION') : ''} ${version.is_yaml ? tag('YAML') : ''}</td>
      <td class="one-line">${esc(version.note || '')}</td>
      <td class="one-line muted">${esc(version.origins.join(', '))}</td>
      <td><button class="btn sm" data-act="prompts_pick" data-id="${version.version}"
        ${version.is_active || prompts.busy ? 'disabled' : ''}>Pick active</button>
        <button class="linkbtn" data-act="prompts_open" data-id="${version.version}" ${prompts.busy ? 'disabled' : ''}>Open</button></td>
    </tr>`).join('');
}

function renderCompare(family) {
  const options = (selected) => `<option value="" ${!selected ? 'selected' : ''}>Select version</option>` + family.versions.map((version) =>
    `<option value="${version.version}" ${String(version.version) === selected ? 'selected' : ''}>v${version.version}</option>`).join('');
  const lines = prompts.diff ? prompts.diff.lines.map((line) =>
    `<div class="diff-line ${line.op}">${line.op === 'add' ? '+' : line.op === 'remove' ? '-' : ' '}${esc(line.text)}</div>`).join('') : '';
  return `<div class="cal-line">
      <label>Compare from <select class="input" data-change="prompts_from" aria-label="Compare from">${options(prompts.from)}</select></label>
      <label>Compare to <select class="input" data-change="prompts_to" aria-label="Compare to">${options(prompts.to)}</select></label>
      ${prompts.diff ? `<span class="muted">+${prompts.diff.added} −${prompts.diff.removed}</span>` : ''}
    </div>
    ${lines ? `<div class="diff">${lines}</div>` : ''}`;
}

function renderRefineMetrics(detail) {
  if (prompts.kind === 'translation') {
    const rows = detail.translation_refine_metrics.map((metric) => `<tr>
      <td>${esc(metric.run_id)}</td><td class="num">${metric.round}</td>
      <td>${rateText(metric.error_rate)}</td><td class="num">${metric.pairs}</td>
      <td class="one-line">${esc(metric.translator_model || '')}</td>
      <td class="num">${metric.paired_validation_version ? 'v' + metric.paired_validation_version : '—'}</td>
      <td>${metric.passed ? tag('PASS') : tag('FAIL')}</td></tr>`).join('');
    return table(['Run', ['Round', 'num'], 'Error rate', ['Pairs', 'num'], 'Translator', ['Validation', 'num'], 'Result'], rows,
      { empty: 'No refinement round used this prompt.' });
  }
  const rows = detail.validation_refine_metrics.map((metric) => `<tr>
    <td>${esc(metric.run_id)}</td><td class="num">${metric.round}</td>
    <td class="num">${numText(metric.kappa)}</td><td class="num">${numText(metric.raw_agreement)}</td>
    <td>${rateText(metric.planted_caught)}</td>
    <td class="one-line">${esc((metric.judge_models || []).join(', '))}</td>
    <td class="num">${metric.paired_translation_version ? 'v' + metric.paired_translation_version : '—'}</td>
    <td>${metric.passed ? tag('PASS') : tag('FAIL')}</td></tr>`).join('');
  return table(['Run', ['Round', 'num'], 'Kappa', ['Agreement', 'num'], 'Planted caught', 'Judges', ['Translation', 'num'], 'Result'], rows,
    { empty: 'No refinement round used this prompt.' });
}

function renderEvaluationMetrics(detail) {
  if (prompts.kind === 'translation') {
    const rows = detail.translation_evaluation_metrics.map((metric) => `<tr>
      <td>${esc(metric.run_id)}</td><td>${esc(metric.phase)}</td><td class="one-line">${esc(metric.name)}</td>
      <td>${rateText(metric.translation_errors)}</td><td>${rateText(metric.repair_success)}</td>
      <td>${rateText(metric.missed_errors)}</td>
      <td class="num">${costText(metric.cost_per_pair)}</td>
      <td class="num">${metric.paired_validation_version ? 'v' + metric.paired_validation_version : '—'}</td></tr>`).join('');
    return table(['Run', 'Phase', 'Combination', 'Translation errors', 'Repair success', 'Missed errors', ['Cost / pair', 'num'], ['Validation', 'num']], rows,
      { empty: 'No calibration evaluation used this prompt.' });
  }
  const rows = detail.validation_evaluation_metrics.map((metric) => `<tr>
    <td>${esc(metric.run_id)}</td><td>${esc(metric.phase)}</td><td class="one-line">${esc(metric.name)}</td>
    <td>${rateText(metric.recall)}</td><td class="num">${numText(metric.recall_bound)}</td>
    <td>${rateText(metric.precision)}</td><td>${rateText(metric.missed_errors)}</td>
    <td class="num">${metric.paired_translation_version ? 'v' + metric.paired_translation_version : '—'}</td></tr>`).join('');
  const mainTable = table(['Run', 'Phase', 'Combination', 'Recall', ['Recall bound', 'num'], 'Precision', 'Missed errors', ['Translation', 'num']], rows,
    { empty: 'No calibration evaluation used this prompt.' });
  const seenRuns = new Set();
  const judgeRows = [];
  const plantedRows = [];
  for (const metric of detail.validation_evaluation_metrics) {
    if (metric.phase !== 'grid' || seenRuns.has(metric.run_id)) continue;
    seenRuns.add(metric.run_id);
    for (const judge of metric.judges || []) {
      judgeRows.push(`<tr><td>${esc(metric.run_id)}</td><td>${esc(judge.judge)}</td><td>${rateText(judge.recall)}</td><td>${rateText(judge.precision)}</td></tr>`);
    }
    for (const entry of metric.planted || []) {
      plantedRows.push(`<tr><td>${esc(metric.run_id)}</td><td>${esc(entry.judge)}</td><td>${esc(entry.kind)}</td><td>${rateText(entry.recall)}</td></tr>`);
    }
  }
  const judgeSection = judgeRows.length
    ? `<h4>Judge breakdown</h4>${table(['Run', 'Judge', 'Recall', 'Precision'], judgeRows.join(''))}`
    : '';
  const plantedSection = plantedRows.length
    ? `<h4>Planted error recall</h4>${table(['Run', 'Judge', 'Error kind', 'Recall'], plantedRows.join(''))}`
    : '';
  return mainTable + judgeSection + plantedSection;
}

function renderRunsTable(detail) {
  const rows = detail.runs.map((run) => `<tr>
    <td class="id"><a href="#/dashboard?run=${encodeURIComponent(run.run_id)}">${esc(run.run_id)}</a></td>
    <td>${esc(run.mode === 'production' ? 'Production' : 'Trial run')}</td>
    <td>${status(run.status.toUpperCase())}</td>
    <td class="num">${fmt(run.validated)} / ${fmt(run.total_pairs)}</td>
    <td class="num">${run.paired_version ? 'v' + run.paired_version : '—'}</td></tr>`).join('');
  return table(['Run', 'Type', 'Status', ['Validated', 'num'], ['Paired', 'num']], rows, { empty: 'No run used this prompt.' });
}

function renderDetail() {
  const detail = prompts.detail;
  if (!detail) return noData('Open a version to read its content and metrics.');
  return `<section><h3>Content</h3><pre class="prompt-content">${esc(detail.content)}</pre></section>
    <h3>Refine rounds</h3>${renderRefineMetrics(detail)}
    <h3>Evaluations</h3>${renderEvaluationMetrics(detail)}
    <h3>Runs</h3>${renderRunsTable(detail)}`;
}

function renderLockedPolicies(overview) {
  if (!overview.locked_policies.length) return '';
  const rows = overview.locked_policies.map((policy) => `<tr>
    <td><b>${esc(policy.calibration_run_id)}</b></td>
    <td class="one-line">${esc(policy.policy_version || '')}</td>
    <td>${policy.eligible ? tag('READY') : tag('BLOCKED')}</td>
    <td class="num">${policy.translation_version ? 'v' + policy.translation_version : '—'}</td>
    <td class="num">${policy.validation_version ? 'v' + policy.validation_version : '—'}</td>
    <td>${policy.eligible
      ? `<button class="btn sm" data-act="prompts_activate_production" data-run="${esc(policy.calibration_run_id)}" ${prompts.busy ? 'disabled' : ''}>Activate for production</button>`
      : `<span class="muted">${esc(policy.ineligible_reason || '')}</span>`}</td></tr>`).join('');
  return card('Calibrated production policies',
    table(['Run', 'Policy', 'State', ['Translation', 'num'], ['Validation', 'num'], ''], rows));
}

SCREENS.prompts = {
  title: 'Prompts',
  panes: true,
  render() {
    const overview = prompts.overview;
    const tabs = `<div class="row" role="tablist" aria-label="Prompt family">
      <button class="btn sm" role="tab" aria-selected="${prompts.kind === 'translation'}" data-act="prompts_tab" data-kind="translation" ${prompts.busy ? 'disabled' : ''}>Translation</button>
      <button class="btn sm" role="tab" aria-selected="${prompts.kind === 'validation'}" data-act="prompts_tab" data-kind="validation" ${prompts.busy ? 'disabled' : ''}>Validation</button>
    </div>`;
    const head_ = head('Prompts', 'Version the translation and validation prompts, compare them and activate a calibrated policy for production.');
    if (!overview) {
      return `${head_}${tabs}${prompts.busy ? `<div role="status" class="cal-line">${stIcon('run')} ${esc(prompts.busy)}</div>` : ''}
        ${prompts.error ? `<div role="alert" class="msg">${esc(prompts.error)}</div>` : ''}`;
    }
    const family = overview[prompts.kind];
    const form = `<form data-submit="prompts_create">
      <label class="field">New ${esc(prompts.kind)} prompt<textarea class="input" name="content" rows="4" data-input="prompts_content" ${prompts.busy ? 'disabled' : ''}>${esc(prompts.content)}</textarea></label>
      <label class="field">Note (optional)<input class="input" name="note" data-input="prompts_note" value="${esc(prompts.note)}" ${prompts.busy ? 'disabled' : ''}></label>
      <div class="cal-line">
        <button class="btn" ${prompts.busy ? 'disabled' : ''}>Create</button>
        <button class="btn" type="button" data-act="prompts_create_activate" ${prompts.busy ? 'disabled' : ''}>Create &amp; activate</button>
        <span class="hint">Active prompts apply to calibration and trial runs without a restart.</span>
      </div></form>`;
    const left = `${renderProductionStrip(overview.production)}${tabs}
      ${prompts.error ? `<div role="alert" class="msg">${esc(prompts.error)}</div>` : ''}
      ${prompts.busy ? `<div role="status" class="cal-line">${stIcon('run')} ${esc(prompts.busy)}</div>` : ''}
      ${card(`New ${prompts.kind} version`, form)}
      ${card(`${prompts.kind === 'translation' ? 'Translation' : 'Validation'} versions`,
        table(['Version', 'State', 'Note', 'Seen in', ''], renderVersionRows(family), { empty: 'No version yet.' }))}
      ${card('Compare versions', renderCompare(family))}
      ${renderLockedPolicies(overview)}`;
    return pane('Prompts', left) + pane('Version detail', renderDetail(), '', 'p-side');
  },
  mount(page, first) {
    const hash = location.hash;
    if (!first && hash === prompts.hashKey) return;
    prompts.hashKey = hash;
    const params = new URLSearchParams(hash.split('?')[1] || '');
    const kind = params.get('kind');
    if ((kind === 'translation' || kind === 'validation') && kind !== prompts.kind) {
      prompts.kind = kind;
      prompts.content = '';
      prompts.note = '';
    }
    const version = Number(params.get('version'));
    prompts.version = version || null;
    prompts.detail = null;
    prompts.diff = null;
    prompts.from = prompts.to = '';
    prompts.error = '';
    loadPrompts();
  },
};
