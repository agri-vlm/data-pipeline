SCREENS.newbatch = createSelectionScreen('New batch', 'production');
SCREENS.newbatch.parent = ['report', 'Batches'];

// People learn that a mode is not available before they select a sample.
function renderModeNotice(mode) {
  if (!mode || !pipeline.config || pipeline.config.capabilities[mode]) return '';
  const caps = pipeline.config.capabilities;
  if (mode === 'production' && caps.dry_run) {
    return '<p>Production needs a calibrated policy. Complete <a href="#/calibration">Calibration</a>, then restart the API with the locked configuration. Until then, use <a href="#/dryrun">Trial run</a>.</p>';
  }
  if (mode === 'dry_run' && caps.dry_run_reason) {
    return `<p>Trial run is not available. ${esc(caps.dry_run_reason)} See the setup steps in docs/development/local-development.md.</p>`;
  }
  return '<p>This run mode is not available. Check the pipeline configuration.</p>';
}

// The estimate uses the newest run with the selected delivery that has a cost and at least one verdict.
// Live-priced and batch-priced runs never mix in one estimate.
function renderEstimate(delivery) {
  const run = pipeline.runs.find(item => (item.delivery ?? 'live') === delivery && item.validated && readUsage(item)?.cost != null);
  const { selected_pairs: pairs } = pipeline.selection;
  const prices = delivery === 'batch' ? ' at batch prices' : '';
  return run ? `<p>Estimated cost: ${usd(readUsage(run).cost / run.validated * pairs)} for ${fmt(pairs)} pairs${prices}, from the average of ${esc(runName(run))}.</p>` :
    '<p class="hint">The cost estimate needs one run with token counts.</p>';
}

function renderLaunch(mode) {
  const config = pipeline.config;
  const label = mode === 'production' ? 'production' : 'trial run';
  if (!config?.capabilities[mode]) return '';
  const batchOk = !!config.capabilities.batch_delivery;
  // Without the capability the selector falls back to direct delivery, whatever the saved state says.
  const delivery = batchOk ? pipeline.delivery : 'live';
  return card('Run settings', `<p>Active policy: ${esc(config.active_policy_version ?? 'None')}</p>${renderEstimate(delivery)}
    <form class="row" data-submit="pipeline_start" data-mode="${mode}">
      <label class="field">Run ID (optional)<input class="input" name="run_id" maxlength="128" pattern="[a-zA-Z0-9_\\-]+" placeholder="Automatic" title="Use letters, numbers, hyphens and underscores." autocomplete="off" value="${esc(pipeline.newRunId)}"></label>
      <label class="field">Delivery<select class="input" name="delivery" data-change="run_delivery">
        ${opt('live', delivery, 'Direct')}${batchOk ? opt('batch', delivery, 'Batch') : '<option value="batch" disabled>Batch</option>'}
      </select>${batchOk ? '' : '<span class="hint">Batch delivery needs a batch API on every model. Check the pipeline configuration.</span>'}</label>
      <label class="field">Processing size<input class="input" name="processing_size" type="number" required min="1" value="${esc(pipeline.processingSize)}" data-input="run_size"></label>
      <label class="check"><input type="checkbox" name="auto_repair" ${pipeline.autoRepair ? 'checked' : ''}> Auto repair</label>
      <button class="btn primary">Start ${label}</button></form>`);
}

// Batch delivery sends one provider batch per chunk, so its default chunk is the whole selection.
// Switching back to direct delivery restores the size that direct delivery had, unless the operator edited it.
// The typed run ID and the auto-repair checkbox survive the toggle: read them into the state first.
ACTIONS.run_delivery = el => {
  const form = el.form;
  if (form) {
    pipeline.newRunId = form.elements.run_id.value;
    pipeline.autoRepair = form.elements.auto_repair.checked;
  }
  const next = el.value;
  if (next === pipeline.delivery) return;
  if (next === 'batch') {
    pipeline.liveSize = pipeline.processingSize;
    pipeline.processingSize = pipeline.selection?.selected_pairs || 1;
  } else if (!pipeline.sizeEdited) {
    pipeline.processingSize = pipeline.liveSize;
  }
  pipeline.sizeEdited = false;
  pipeline.delivery = next;
};

// A typed size wins over the delivery default until the delivery changes again.
ACTIONS.run_size = el => {
  if (el.value === '') return;
  pipeline.processingSize = Number(el.value);
  pipeline.sizeEdited = true;
};

ACTIONS.pipeline_start = form => {
  const request = {
    run_id: form.elements.run_id.value.trim() || undefined,
    selection_id: pipeline.selection.selection_id,
    mode: form.dataset.mode,
    delivery: form.elements.delivery.value,
    processing_size: Number(form.elements.processing_size.value),
    auto_repair: form.elements.auto_repair.checked
  };
  pipeline.newRunId = form.elements.run_id.value;
  pipeline.delivery = request.delivery;
  pipeline.processingSize = request.processing_size;
  pipeline.autoRepair = request.auto_repair;
  pipeline.perform('Starting the run', () => pipeline.request('/runs', request), run => {
    pipeline.newRunId = '';
    go('dashboard?run=' + encodeURIComponent(run.run_id));
  });
};
