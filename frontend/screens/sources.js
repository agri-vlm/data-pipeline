// Keep the exact preview request until confirmation. A filter change invalidates both.
class Pipeline {
  datasets = [];
  runs = [];
  processingSize = 1;
  autoRepair = false;
  newRunId = '';
  pending = '';
  error = '';
  revision = 0;

  async request(path, body) {
    const binary = body instanceof File;
    const options = body === undefined ? {} : {
      method: 'POST',
      headers: { 'Content-Type': binary ? 'application/octet-stream' : 'application/json' },
      body: binary ? body : JSON.stringify(body)
    };
    const response = await fetch(SERVER + API + path, options);
    const data = await response.json().catch(() => null);
    if (!response.ok || data === null) {
      const detail = data?.detail;
      throw new Error(Array.isArray(detail) ? detail.map(x => x.msg).join(' ') :
        typeof detail === 'string' ? detail : `Pipeline API returned ${response.status} for ${path}.`);
    }
    return data;
  }

  stop() {
    clearTimeout(this.timer);
    this.revision++;
    this.pending = this.error = '';
  }

  async perform(label, task, apply) {
    this.stop();
    const revision = this.revision;
    this.pending = label;
    if (label) render();
    try {
      const result = await task();
      if (revision === this.revision) apply(result);
    } catch (error) {
      if (revision === this.revision) {
        this.error = error instanceof TypeError ? `The console cannot connect to the pipeline API at ${SERVER}. Refresh the page to check its state.` : error.message;
      }
    } finally {
      if (revision === this.revision) {
        this.pending = '';
        render();
      }
    }
  }

  notice() {
    if (this.error) return `<p role="alert" class="msg">${esc(this.error)}</p>`;
    return `<span role="status">${esc(this.pending)}</span>`;
  }

  loadRuns(action = '') {
    const id = this.runId;
    if (!id) {
      // The API reads each Parquet file to list the sources, so the poll of a live run skips them.
      this.run = this.verdicts = null;
      this.perform(this.runs.length ? '' : 'Loading history', () => Promise.all([
        this.request('/runs'), action === 'poll' ? this.datasets : this.request('/datasets')
      ]), ([runs, datasets]) => {
        this.runs = runs;
        this.datasets = datasets;
        if (runs.some(run => run.status === 'running')) this.timer = setTimeout(() => this.loadRuns('poll'), 2500);
      });
      return;
    }
    if (this.run?.run_id !== id) {
      this.run = this.verdicts = null;
      this.filter = this.pairId = '';
    }
    const path = '/runs/' + encodeURIComponent(id);
    const label = action === 'cancel' ? 'The run stops after the current chunk.' : action ? 'Resuming the run' : this.run ? '' : 'Loading the run';
    this.perform(label, async () => {
      const run = await (action ? this.request(path + '/' + action, {}) : this.request(path));
      // The API publishes the validated count after the whole chunk has finished.
      const changed = run.validated !== this.run?.validated || run.status !== this.run?.status;
      const pairs = changed || !this.verdicts || label ? await this.request(path + '/pairs') : this.verdicts;
      // The number of a run is its place in the list of all runs.
      const runs = this.runs.some(item => item.run_id === id) ? this.runs : await this.request('/runs');
      return { run, pairs, runs };
    }, ({ run, pairs, runs }) => {
      this.runs = runs;
      this.run = run;
      this.verdicts = pairs;
      if (run.status === 'running') this.timer = setTimeout(() => this.loadRuns(), 1500);
    });
  }

  loadSources() {
    this.perform('Loading sources', () => Promise.all([this.request('/datasets'), this.request('/pipeline/config')]),
      ([datasets, config]) => {
        this.datasets = datasets;
        this.config = config;
        if (!datasets.some(d => d.dataset_id === this.options?.dataset_id)) this.choose(datasets[0]);
      });
  }

  choose(dataset) {
    this.selection = this.preview = null;
    this.options = dataset && {
      dataset_id: dataset.dataset_id, sample_size: Math.min(50, dataset.eligible_pairs) || 1,
      seed: 42, method: 'random', splits: [], crops: [], question_types: []
    };
  }

  upload(file) {
    this.perform('Importing the Parquet file', () => this.request('/datasets/import?name=' + encodeURIComponent(file.name.replace(/\.parquet$/i, '').slice(0, 120)), file), dataset => {
      this.datasets = [dataset, ...this.datasets.filter(d => d.dataset_id !== dataset.dataset_id)];
      this.choose(dataset);
    });
  }

  sample(confirm) {
    const path = confirm ? '/selections' : '/selections/preview';
    this.perform(confirm ? 'Saving the selection' : 'Selecting samples', () => this.request(path, this.options), result => {
      this.preview = result;
      this.selection = confirm ? result : null;
    });
  }
}

const pipeline = new Pipeline();

// One row per imported file. The selected row supplies the filters and the statistics.
function renderSourceList() {
  const rows = pipeline.datasets.map(d => {
    const isSelected = d.dataset_id === pipeline.options?.dataset_id;
    return `<tr class="${isSelected ? 'sel' : ''}" data-act="sample_source" data-id="${esc(d.dataset_id)}">
      <td class="id"><button type="button" class="linkbtn" aria-pressed="${isSelected}" title="${esc(d.dataset_id)}">${esc(sourceName(d.dataset_id))}</button></td>
      <td class="num">${fmt(d.total_pairs)}</td><td class="num">${fmt(d.images)}</td><td class="num">${fmt(d.crops.length)}</td></tr>`;
  }).join('');
  return table(['Source', ['Samples', 'num'], ['Images', 'num'], ['Crops', 'num']], rows,
    { empty: pipeline.pending || pipeline.error ? 'Sources unavailable' : 'No sources yet. Import a curated Parquet file to start.' });
}

// The right pane: basic facts about the samples that match the filters. Held samples never enter a selection.
function renderSourceStatistics(dataset) {
  const eligible = dataset.distribution.filter(row => row.split !== 'held');
  const allows = (key, value) => !pipeline.options[key].length || pipeline.options[key].includes(value);
  const samples = eligible.filter(row => allows('splits', row.split) && allows('crops', row.crop) && allows('question_types', row.question_type));
  const count = rows => sum(rows.map(row => row.pairs));
  const countBy = key => [...Map.groupBy(samples, row => row[key])].map(([value, rows]) => [sentence(value), count(rows)]);
  const total = count(samples), held = dataset.total_pairs - dataset.eligible_pairs;
  if (!total) return noData('No samples match the filters');
  const splits = SPLITS.filter(([split]) => split !== 'held').map(([split, label, colour]) => [label, count(samples.filter(row => row.split === split)), colour]);
  const findings = sourceFindings(classStats(samples, []));
  return `<div class="statistics">
    <section><h3>Samples by split</h3>${donut(splits, 'samples')}
      <ul class="keys">${splits.map(([label, n, colour]) => `<li class="key" ${n ? '' : 'data-zero'}><i class="sw" style="background:var(${colour})"></i><span>${label}</span><b>${fmt(n)}</b></li>`).join('')}</ul>
      <p class="hint">${total < dataset.eligible_pairs ? `The filters match ${fmt(total)} of ${fmt(dataset.eligible_pairs)} samples.` : `The source has ${fmt(dataset.images)} images in ${fmt(dataset.groups)} groups.`}${held ? ` ${fmt(held)} held samples are not available.` : ''}</p></section>
    ${shareBars('Crops', countBy('crop'), 6)}
    ${shareBars('Diseases', countBy('disease'), 6)}
    ${shareBars('Question type', countBy('question_type'))}
    ${findings.length ? `<section><h3>Check these</h3>${findings.map(f => `<p class="find-i"><b>${f.value}</b><span>${esc(f.label)}</span></p>`).join('')}</section>` : ''}
  </div>`;
}

function renderFilters(dataset, canChoose) {
  const o = pipeline.options;
  const chips = (key, label, values) => values.length ? `<div class="field">${label}<div class="chips">
    ${values.map(value => `<button type="button" class="chip" data-act="sample_filter" data-key="${key}"
      data-id="${esc(value)}" aria-pressed="${o[key].includes(value)}">${esc(sentence(value))}</button>`).join('')}</div></div>` : '';
  return card('Selection', `<form class="add-form" data-submit="sample_preview">
    ${canChoose ? `<label class="field">Source<select class="input" data-change="sample_dataset">
      ${pipeline.datasets.map(d => opt(d.dataset_id, o.dataset_id, sourceName(d.dataset_id))).join('')}</select></label>` : ''}
    <span class="hint">The filters show the values in this source. An empty filter includes all values.</span>
    ${chips('splits', 'Splits', SPLITS.map(([split]) => split).filter(split => split !== 'held' && dataset.splits[split]))}
    ${chips('crops', 'Crops', dataset.crops)}
    ${chips('question_types', 'Question types', dataset.question_types)}
    <div class="row"><label class="field">Method<select class="input" name="method" data-change="sample_method">
      ${['random', 'stratified', 'all'].map(m => opt(m, o.method, sentence(m))).join('')}</select></label>
    ${o.method === 'all' ? '' : `<label class="field">Sample size<input class="input" name="sample_size" type="number" required min="1" value="${esc(o.sample_size)}" data-input="sample_number"></label>`}
    <label class="field">Seed<input class="input" name="seed" type="number" min="0" required value="${esc(o.seed)}" data-input="sample_number"></label>
    <button class="btn primary" ${dataset.eligible_pairs ? '' : 'disabled'}>Preview sample</button></div>
    <span class="hint">The pairs of one group stay together. Thus, the final count can be different from the sample size.</span></form>`);
}

function renderSample() {
  const p = pipeline.preview;
  if (!p) return '';
  const rows = p.preview.map((row, i) => `<tr><td class="num muted" title="${esc(row.pair_id)}">${i + 1}</td><td class="one-line">${esc(sentence(row.split))}</td>
    <td>${esc(row.question_english)}</td><td>${esc(row.answer_english)}</td></tr>`).join('');
  return card(pipeline.selection ? 'Confirmed selection' : 'Sample preview', `
    <p>Selected pairs: ${fmt(p.selected_pairs)} of ${fmt(p.eligible_pairs)}. They come from ${fmt(p.groups)} ${p.groups === 1 ? 'group' : 'groups'}.</p>
    ${table([['Pair', 'num'], 'Split', 'Question', 'Answer'], rows, { empty: 'No pairs match the filters.' })}
    ${pipeline.selection ? `<div class="row">
      ${pipeline.config?.capabilities.calibration ? '<button class="btn" data-act="sample_calibrate">Open Calibration</button>' : ''}
      ${route() !== 'dryrun' ? '<button class="btn" data-go="dryrun">Dry run</button>' : ''}
      ${route() !== 'newbatch' ? newBatchButton() : ''}</div>` :
      `<button class="btn primary" data-act="sample_confirm" ${p.selected_pairs ? '' : 'disabled'}>Confirm selection</button>`}`);
}

ACTIONS.sample_dataset = el => pipeline.choose(pipeline.datasets.find(d => d.dataset_id === el.value));
ACTIONS.sample_source = el => pipeline.choose(pipeline.datasets.find(d => d.dataset_id === el.dataset.id));
ACTIONS.sample_filter = el => {
  const { key, id } = el.dataset;
  const values = pipeline.options[key];
  pipeline.options[key] = values.includes(id) ? values.filter(v => v !== id) : [...values, id];
  pipeline.preview = pipeline.selection = null;
};
ACTIONS.sample_method = el => {
  pipeline.options.method = el.value;
  if (el.value === 'all') pipeline.options.sample_size = 1;
  pipeline.preview = pipeline.selection = null;
};
ACTIONS.sample_number = el => {
  pipeline.options[el.name] = el.value === '' ? '' : Number(el.value);
  pipeline.preview = pipeline.selection = null;
  document.getElementById('sample-result').replaceChildren();
};
ACTIONS.sample_preview = () => pipeline.sample(false);
ACTIONS.sample_confirm = () => pipeline.sample(true);
ACTIONS.sample_upload = el => { if (el.files[0]) pipeline.upload(el.files[0]); };
ACTIONS.sample_calibrate = () => {
  try {
    sessionStorage.setItem('calibration.selection', pipeline.selection.selection_id);
    go('calibration');
  } catch (error) { pipeline.error = error.message; }
};
ACTIONS.sample_reload = () => pipeline.loadSources();

function createSelectionScreen(title, mode) {
  return {
    title,
    panes: true,
    mount(page, first) { if (first) pipeline.loadSources(); },
    unmount() { pipeline.stop(); },
    render() {
      const dataset = pipeline.datasets.find(d => d.dataset_id === pipeline.options?.dataset_id);
      const upload = `<label class="btn primary">Import Parquet<input class="sr" type="file" accept=".parquet" data-change="sample_upload" ${pipeline.pending ? 'disabled' : ''}></label>`;
      const actions = `<div class="row">${refreshButton('sm', 'sample_reload', !!pipeline.pending)}${mode ? '<button class="btn" data-go="sources">Import a source</button>' : upload}</div>`;
      const list = `${head(title, mode ? '' : 'Import a file, then select the samples to use.', actions)}
        ${pipeline.notice()}
        <fieldset class="pipeline-form" ${pipeline.pending ? 'disabled' : ''}>
          ${mode ? '' : renderSourceList()}
          ${dataset ? renderFilters(dataset, !!mode) : mode && !pipeline.pending && !pipeline.error ? noData('No sources yet') : ''}
          <div id="sample-result">${renderSample()}${mode && pipeline.selection ? renderLaunch(mode) : ''}</div>
        </fieldset>`;
      return pane(title, list) + (dataset ? pane('Statistics', renderSourceStatistics(dataset), '', 'p-side') : '');
    }
  };
}

SCREENS.sources = createSelectionScreen('Sources');
SCREENS.dryrun = createSelectionScreen('Dry run', 'dry_run');
