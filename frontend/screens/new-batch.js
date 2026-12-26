SCREENS.newbatch = createSelectionScreen('New batch', 'production');
SCREENS.newbatch.parent = ['report', 'Batches'];

function renderLaunch(mode) {
  const config = pipeline.config;
  const label = mode === 'production' ? 'production' : 'dry run';
  return card('Run settings', `<p>Active policy: ${esc(config?.active_policy_version ?? 'None')}</p>
    ${config?.capabilities[mode] ? `<form class="row" data-submit="pipeline_start" data-mode="${mode}">
      <label class="field">Processing size<input class="input" name="processing_size" type="number" required min="1" value="${esc(pipeline.processingSize)}"></label>
      <label><input type="checkbox" name="auto_repair" ${pipeline.autoRepair ? 'checked' : ''}> Auto repair</label>
      <button class="btn primary">Start ${label}</button></form>` :
      '<p>This run mode is not available. Check the pipeline configuration.</p>'}`);
}

ACTIONS.pipeline_start = form => {
  const request = {
    run_id: 'run_' + crypto.randomUUID(),
    selection_id: pipeline.selection.selection_id,
    mode: form.dataset.mode,
    processing_size: Number(form.elements.processing_size.value),
    auto_repair: form.elements.auto_repair.checked
  };
  pipeline.processingSize = request.processing_size;
  pipeline.autoRepair = request.auto_repair;
  pipeline.perform('Starting the run', () => pipeline.request('/runs', request), run => {
    go('dashboard?run=' + encodeURIComponent(run.run_id));
  });
};
