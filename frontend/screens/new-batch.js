SCREENS.newbatch = createSelectionScreen('New batch', 'production');
SCREENS.newbatch.parent = ['report', 'Batches'];

// People learn that a mode is not available before they select a sample.
function renderModeNotice(mode) {
  if (!mode || !pipeline.config || pipeline.config.capabilities[mode]) return '';
  return `<p>${mode === 'production' && pipeline.config.capabilities.dry_run ?
    'Production needs a calibrated policy. Complete <a href="#/calibration">Calibration</a>, then restart the API with the locked configuration. Until then, use <a href="#/dryrun">Trial run</a>.' :
    'This run mode is not available. Check the pipeline configuration.'}</p>`;
}

// The estimate uses the newest run that has a cost and at least one verdict.
function renderEstimate() {
  const run = pipeline.runs.find(item => item.validated && readUsage(item)?.cost != null);
  const { selected_pairs: pairs } = pipeline.selection;
  return run ? `<p>Estimated cost: ${usd(readUsage(run).cost / run.validated * pairs)} for ${fmt(pairs)} pairs, from the average of ${esc(runName(run))}.</p>` :
    '<p class="hint">The cost estimate needs one run with token counts.</p>';
}

function renderLaunch(mode) {
  const config = pipeline.config;
  const label = mode === 'production' ? 'production' : 'trial run';
  if (!config?.capabilities[mode]) return '';
  return card('Run settings', `<p>Active policy: ${esc(config.active_policy_version ?? 'None')}</p>${renderEstimate()}
    <form class="row" data-submit="pipeline_start" data-mode="${mode}">
      <label class="field">Run ID (optional)<input class="input" name="run_id" maxlength="128" pattern="[a-zA-Z0-9_\\-]+" placeholder="Automatic" title="Use letters, numbers, hyphens and underscores." autocomplete="off" value="${esc(pipeline.newRunId)}"></label>
      <label class="field">Processing size<input class="input" name="processing_size" type="number" required min="1" value="${esc(pipeline.processingSize)}"></label>
      <label class="check"><input type="checkbox" name="auto_repair" ${pipeline.autoRepair ? 'checked' : ''}> Auto repair</label>
      <button class="btn primary">Start ${label}</button></form>`);
}

ACTIONS.pipeline_start = form => {
  const request = {
    run_id: form.elements.run_id.value || 'run_' + crypto.randomUUID(),
    selection_id: pipeline.selection.selection_id,
    mode: form.dataset.mode,
    processing_size: Number(form.elements.processing_size.value),
    auto_repair: form.elements.auto_repair.checked
  };
  pipeline.newRunId = form.elements.run_id.value;
  pipeline.processingSize = request.processing_size;
  pipeline.autoRepair = request.auto_repair;
  pipeline.perform('Starting the run', () => pipeline.request('/runs', request), run => {
    pipeline.newRunId = '';
    go('dashboard?run=' + encodeURIComponent(run.run_id));
  });
};
