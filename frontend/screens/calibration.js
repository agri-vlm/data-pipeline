// Open a run without making any model calls. Only the step button can start inference.
const CAL_STEPS = {
  refine: ['Refine', 'Check the prompts on a small sample.'],
  grid: ['Grid', 'Compare the candidates with the baseline.'],
  final: ['Final', 'Test the selected candidate on held-out pairs.']
};
const cal = { draft: null, id: '', selection: '', run: null, busy: '', error: '', configError: '', index: 0 };
try { cal.id = sessionStorage.getItem('calibration.run') || ''; } catch (_) { /* Storage can be disabled. */ }

// Only the answers are local. A different run or a changed sheet never inherits them.
function updateGradeDraft(field, value) {
  const { items, revision } = cal.run.sheet;
  items[cal.index][field] = value;
  try {
    sessionStorage.setItem(`calibration.${cal.id}.${revision}`, JSON.stringify(items.map(({ has_error, note }) => [has_error, note])));
  } catch (_) {
    cal.error = 'This tab cannot keep a draft. Save the complete sheet before you reload the page.';
  }
}

async function requestCalibration(action, path = '', method = 'GET', body) {
  if (cal.busy) return;
  cal.busy = action;
  cal.error = '';
  const id = cal.id.trim();
  try {
    const options = { method, cache: 'no-store' };
    if (body) Object.assign(options, { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const sample = cal.selection ? '?selection_id=' + encodeURIComponent(cal.selection) : '';
    const response = await fetch(`${SERVER}${API}/calibration/${encodeURIComponent(id)}${path}${sample}`, options);
    const result = await response.json();
    if (!response.ok) {
      const detail = result.detail;
      throw new Error(Array.isArray(detail) ? detail.map((item) => item.msg).join(' ') : detail || response.statusText);
    }
    cal.run = result;
    cal.configError = '';
    // The run now keeps its sample. Another run must not receive it.
    if (result.selection_id) cal.selection = '';
    try {
      sessionStorage.setItem('calibration.run', id);
      if (result.selection_id) sessionStorage.removeItem('calibration.selection');
      if (method === 'PUT') sessionStorage.removeItem(`calibration.${id}.${body.revision}`);
      if (result.sheet) {
        const draft = JSON.parse(sessionStorage.getItem(`calibration.${id}.${result.sheet.revision}`));
        if (draft) result.sheet.items.forEach((item, i) => { [item.has_error, item.note] = draft[i]; });
      }
    } catch (_) { /* The sheet from the API is still usable. */ }
    cal.index = result.sheet ? Math.max(0, result.sheet.items.findIndex((item) => item.has_error === null)) : 0;
  } catch (error) {
    cal.error = error instanceof TypeError ? `The console cannot connect to the pipeline API at ${SERVER}. Open the run again to check its progress.` : error.message;
  } finally {
    cal.busy = '';
    if (route() === 'calibration') render();
  }
}

ACTIONS.cal_clear = () => {
  cal.draft = null;
  cal.selection = cal.id = cal.error = cal.configError = '';
  cal.run = null;
  try {
    sessionStorage.removeItem('calibration.selection');
    sessionStorage.removeItem('calibration.run');
  } catch (_) { /* Only the in-memory run needs clearing. */ }
};
ACTIONS.cal_id = el => { cal.draft = el.value; };
ACTIONS.cal_open = (form) => {
  cal.id = form.elements.run.value.trim();
  cal.draft = null;
  cal.run = null;
  requestCalibration('Opening run');
};
ACTIONS.cal_step = () => {
  const verb = cal.run.result_pending ? 'Calculating' : 'Running';
  requestCalibration(`${verb} ${CAL_STEPS[cal.run.step][0]}`, '/' + cal.run.step, 'POST', {});
};
ACTIONS.cal_move = (el) => { cal.index += Number(el.dataset.by); };
ACTIONS.cal_note = (el) => { updateGradeDraft('note', el.value); };
ACTIONS.cal_grade = (el) => { updateGradeDraft('has_error', el.dataset.v === 'yes'); };
ACTIONS.cal_save = () => {
  const { items, revision } = cal.run.sheet;
  const grades = items.map(({ item_id, has_error, note }) => ({ item_id, has_error, note }));
  requestCalibration('Saving grades', '/grades', 'PUT', { revision, grades });
};

// The active prompt versions and the production state come from the prompts screen state.
function loadPromptsOverview() {
  fetch(`${SERVER}${API}/prompts`, { cache: 'no-store' })
    .then((response) => (response.ok ? response.json() : null))
    .then((overview) => {
      if (!overview) return;
      promptsOverview = overview;
      if (route() === 'calibration') render();
    })
    .catch(() => {});
}

// Probe the API on screen open. A missing calibration section returns 503 on every route.
// The probe reads a run ID that does not exist, so it starts no work and makes no model calls.
function checkCalibrationConfig() {
  fetch(`${SERVER}${API}/calibration/config-check`, { cache: 'no-store' })
    .then(async (response) => {
      if (response.status !== 503) return;
      const result = await response.json().catch(() => null);
      const detail = result?.detail;
      if (typeof detail === 'string' && detail.startsWith('The config needs the sections:')) {
        cal.configError = detail;
        if (route() === 'calibration') render();
      }
    })
    .catch(() => { /* The API may be unreachable. Opening a run shows the connection error. */ });
}

ACTIONS.cal_activate_production = () => {
  if (cal.busy || !cal.run) return;
  cal.busy = 'Activating production';
  cal.error = '';
  render();
  fetch(`${SERVER}${API}/prompts/production/activate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ calibration_run_id: cal.run.run_id }),
  })
    .then(async (response) => {
      const result = await response.json().catch(() => null);
      if (!response.ok) {
        const detail = result?.detail;
        throw new Error(Array.isArray(detail) ? detail.map((item) => item.msg).join(' ') : detail || response.statusText);
      }
      promptsOverview = result;
      refreshPipelineConfig();
    })
    .catch((error) => { cal.error = error.message; })
    .finally(() => {
      cal.busy = '';
      if (route() === 'calibration') render();
    });
};

// The active prompt versions, with links to the prompts screen.
function renderActivePrompts() {
  if (!promptsOverview) return '';
  const link = (kind, family) => family.active_version
    ? `<a href="#/prompts?kind=${kind}&version=${family.active_version}">${kind === 'translation' ? 'Translation' : 'Validation'} v${family.active_version}</a>`
    : `<span class="muted">No ${kind} prompt</span>`;
  return `<div class="cal-line">Active prompts: ${link('translation', promptsOverview.translation)}, ${link('validation', promptsOverview.validation)}</div>`;
}

function renderBlindSheet(items) {
  const index = cal.index, item = items[index], graded = items.filter((row) => row.has_error !== null).length;
  const text = (language, title) => `<section><h3>${title}</h3><p>${esc(item['question_' + language])}</p><p>${esc(item['answer_' + language])}</p></section>`;
  const grade = (value, label) => `<button class="btn" data-act="cal_grade" data-v="${value}" aria-pressed="${item.has_error === (value === 'yes')}">${label}</button>`;
  return card('Blind grading', `
    <fieldset class="cal-form" ${cal.busy ? 'disabled' : ''}>
      ${progress(graded, items.length, 'graded', '--s-pass')}
      <div class="cal-pair">${text('english', 'English')}${text('vietnamese', 'Vietnamese')}</div>
      <div class="cal-line"><b>Does the translation contain an error?</b>${grade('no', 'No')}${grade('yes', 'Yes')}</div>
      <label class="field">Note (optional)<textarea class="input" rows="2" data-input="cal_note">${esc(item.note)}</textarea></label>
      <div class="cal-line">
        <button class="btn" data-act="cal_move" data-by="-1" ${index === 0 ? 'disabled' : ''}>Previous</button>
        <span aria-live="polite">${index + 1} / ${items.length}</span>
        <button class="btn" data-act="cal_move" data-by="1" ${index + 1 === items.length ? 'disabled' : ''}>Next</button>
        <span class="spacer"></span><button class="btn primary" data-act="cal_save" ${graded === items.length ? '' : 'disabled'}>Save grades</button>
      </div>
      <span class="hint">The drafts stay in this tab. To continue the run, save all grades.</span>
    </fieldset>`, `<span class="muted">${esc(item.pair_id)}</span>`);
}

function renderCalibrationRun(run) {
  if (run.sheet) return renderBlindSheet(run.sheet.items);
  const title = CAL_STEPS[run.step][0];
  let body;
  if (run.status === 'locked') {
    const inProduction = promptsOverview?.production?.active && promptsOverview.production.calibration_run_id === run.run_id;
    body = `${status('LOCKED')} <b>${esc(run.policy_version)}</b>` + (inProduction
      ? '<p><span class="tag t-ok">ACTIVE IN PRODUCTION</span></p><p class="hint">New production runs start on this policy.</p>'
      : `<p>To use this policy, activate it for production. New runs start on it without a restart.</p>
         <div class="cal-line"><button class="btn primary" data-act="cal_activate_production" ${cal.busy ? 'disabled' : ''}>Activate for production</button></div>`);
  } else if (run.status === 'failed') {
    const advice = run.step === 'refine'
      ? 'Update the prompts on the <a href="#/prompts">Prompts screen</a> and open this run again.'
      : 'Read the report before you start a new run.';
    body = `${status('FAILED')} ${advice}`;
  } else {
    const label = run.result_pending ? `Calculate ${title} result` : `Run ${title}`;
    const hint = run.result_pending
      ? 'This uses the saved model responses. It causes no new model costs.'
      : `This step can cause model costs.${run.step === 'final' ? ' It reserves held-out groups for this candidate.' : ''}`;
    body = `<div class="cal-line"><button class="btn primary" data-act="cal_step" ${cal.busy ? 'disabled' : ''}>${label}</button>
      <span class="hint">${hint}</span></div>`;
  }
  // The round result shows the agreement against the required value. The FAILED stamp already shows on a failed run.
  const roundResult = run.round_result
    ? `<div class="cal-line">${run.status === 'failed' ? '' : status('PASSED')}
        <span>Agreement: ${run.round_result.kappa !== null ? run.round_result.kappa.toFixed(3) : 'not measured'}
        (required: ${run.round_result.agreement_floor})</span></div>`
    : '';
  return card(esc(run.run_id), body + roundResult, run.candidate ? `Candidate: ${esc(run.candidate)}` : '') +
    (run.report ? `<details class="card"><summary class="card-h">Calibration report</summary><pre class="card-b cal-report">${esc(run.report)}</pre></details>` : '');
}

SCREENS.calibration = {
  title: 'Calibration',
  render() {
    const { run, busy, error, configError } = cal;
    const steps = Object.entries(CAL_STEPS).map(([id, [label, description]], index) =>
      `<li ${run?.step === id ? 'aria-current="step"' : ''}><b>Step ${index + 1}: ${label}</b><span class="hint">${description}</span></li>`).join('');
    return `${head('Calibration', 'Refine prompts, select a model combination and lock the tested policy.')}
      ${configError ? `<div role="alert" class="msg">${esc(configError)} See the setup steps under "Run calibration" in docs/development/local-development.md.</div>` : ''}
      ${cal.selection || run?.selection_id ? `<div class="cal-line">
        <span>Confirmed sample: ${esc((cal.selection || run.selection_id).slice(0, 12))}</span>
        <button class="btn sm" data-act="cal_clear" ${busy ? 'disabled' : ''}>Switch run</button>
      </div>` : '<span class="hint">A new run uses the configured Parquet file. <a href="#/sources">Select a sample</a></span>'}
      ${renderActivePrompts()}
      <form class="cal-line" data-submit="cal_open">
        <label for="cal-id">Run ID</label>
        <input class="input" id="cal-id" name="run" data-input="cal_id" value="${esc(cal.draft ?? cal.id)}" required maxlength="64" pattern="[a-zA-Z0-9_\\-]+" placeholder="pilot-1" ${busy ? 'disabled' : ''}>
        <button class="btn" ${busy ? 'disabled' : ''}>Open run</button>
        <span class="hint">Use a new ID to start a trial.</span>
      </form>
      <ol class="cal-steps">${steps}</ol>
      ${busy ? `<div role="status" class="cal-line">${stIcon('run')} ${esc(busy)}</div>` : ''}
      ${error ? `<div role="alert" class="msg">${esc(error)}</div>` : ''}
      ${run ? renderCalibrationRun(run) : ''}`;
  },
  mount(page, first) {
    if (first) { loadPromptsOverview(); checkCalibrationConfig(); }
    if (!first || cal.busy) return;
    let selection;
    try { selection = sessionStorage.getItem('calibration.selection'); } catch (_) { /* Use the configured source. */ }
    if (selection && selection !== cal.selection) {
      cal.selection = selection;
      cal.run = null;
      cal.draft = null;
      cal.id = cal.error = '';
      queueMicrotask(() => { if (route() === 'calibration') render(); });
      return;
    }
    if (cal.id && !cal.run) {
      requestCalibration('Opening run');
      queueMicrotask(() => { if (route() === 'calibration') render(); });
    }
  }
};
