// Keep the exact preview request until confirmation. A filter change invalidates both.
class Pipeline {
  datasets = [];
  rawSources = [];
  rawPending = '';
  rawError = '';
  runs = [];
  processingSize = 1;
  delivery = 'live';
  liveSize = 1;
  sizeEdited = false;
  autoRepair = false;
  newRunId = '';
  pending = '';
  error = '';
  revision = 0;

  async request(path, body, method = body === undefined ? 'GET' : 'POST') {
    const binary = body instanceof File || body instanceof Blob;
    const options = { method };
    if (body !== undefined) {
      options.headers = { 'Content-Type': binary ? 'application/octet-stream' : 'application/json' };
      options.body = binary ? body : JSON.stringify(body);
    }
    const response = await fetch(SERVER + API + path, options);
    const data = await response.json().catch(() => null);
    if (!response.ok || data === null) {
      const detail = data?.detail;
      if (response.status === 413 && binary) throw new Error(`${body.name || 'File'} exceeds the server upload limit.`);
      if (Array.isArray(detail)) {
        const messages = detail.map(issue => {
          const field = issue.loc?.slice(1).join('.');
          return field ? `${field}: ${issue.msg}` : issue.msg || String(issue);
        });
        throw new Error(messages.join(' · '));
      }
      throw new Error(
        typeof detail === 'string' ? detail : `Pipeline API returned ${response.status} for ${path}.`);
    }
    return data;
  }

  requestIngestion(path, { method = 'GET', body } = {}) {
    return this.request('/ingestion' + path, body, method);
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
    const label = action === 'cancel'
      ? this.run?.delivery === 'batch'
        ? 'Cancelling the pending provider batches. Completed results are kept.'
        : 'The run stops after the current chunk.'
      : action ? 'Resuming the run' : this.run ? '' : 'Loading the run';
    this.perform(label, async () => {
      const run = await (action ? this.request(path + '/' + action, {}) : this.request(path));
      // The API publishes the validated count after the whole chunk has finished.
      const changed = run.validated !== this.run?.validated || run.status !== this.run?.status ||
        run.counts_by_status.pending !== this.run?.counts_by_status.pending;
      const pairs = changed || !this.verdicts || label ? await this.request(path + '/pairs') : this.verdicts;
      // The number of a run is its place in the list of all runs.
      const runs = this.runs.some(item => item.run_id === id)
        ? this.runs.map(item => item.run_id === id ? run : item)
        : await this.request('/runs');
      return { run, pairs, runs };
    }, ({ run, pairs, runs }) => {
      this.runs = runs;
      this.run = run;
      this.verdicts = pairs;
      if (run.status === 'running') this.timer = setTimeout(() => this.loadRuns(), 1500);
    });
  }

  loadSources() {
    this.rawError = '';
    this.perform('Loading sources', () => Promise.all([
      this.request('/datasets'),
      this.request('/pipeline/config'),
      this.request('/runs'),
      this.requestIngestion('/sources').catch(err => {
        this.rawError = err instanceof TypeError ? `Cannot connect to the ingestion API at ${SERVER}.` : err.message;
        return this.rawSources;
      })
    ]),
      ([datasets, config, runs, rawSources]) => {
        this.runs = runs;
        this.datasets = datasets;
        this.config = config;
        this.rawSources = Array.isArray(rawSources) ? rawSources : [];
        if (!datasets.some(d => d.dataset_id === this.options?.dataset_id)) this.choose(datasets[0]);
      });
  }

  upsertRawSource(source) {
    if (!source) return;
    const key = s => `${s.name}/${s.revision}`;
    const idx = this.rawSources.findIndex(s => key(s) === key(source));
    if (idx >= 0) this.rawSources[idx] = source;
    else this.rawSources = [source, ...this.rawSources];
  }

  async runRawTask(label, task) {
    this.rawError = '';
    this.rawPending = label;
    render();
    try {
      this.upsertRawSource(await task());
    } catch (error) {
      this.rawError = error instanceof TypeError ? `Cannot connect to the ingestion API at ${SERVER}.` : error.message;
    } finally {
      this.rawPending = '';
      render();
    }
  }

  async renameDataset(datasetId, name) {
    const updated = await this.request(`/datasets/${encodeURIComponent(datasetId)}`, { name }, 'PATCH');
    this.datasets = this.datasets.map(d => d.dataset_id === datasetId ? updated : d);
    if (S.report) S.report.loadedList = false;
    return updated;
  }

  async deleteDataset(datasetId) {
    const result = await this.request(`/datasets/${encodeURIComponent(datasetId)}`, {}, 'DELETE');
    this.datasets = this.datasets.filter(d => d.dataset_id !== datasetId);
    if (S.report) S.report.loadedList = false;
    // Clear a pending calibration selection that referenced a deleted selection.
    const pendingCal = S.cal?.selection || sessionStorage.getItem('calibration.selection');
    if (pendingCal && result.selection_ids.includes(pendingCal)) {
      ACTIONS.cal_clear?.();
      sessionStorage.removeItem('calibration.selection');
    }
    if (S.eda?.source === datasetId) S.eda.source = '';
    if (S.dash?.source === datasetId) S.dash.source = null;
    if (this.options?.dataset_id === datasetId) this.choose(this.datasets[0]);
    return result;
  }

  async updateSource(name, revision, settings) {
    const updated = await this.requestIngestion(
      `/sources/${encodeURIComponent(name)}/${encodeURIComponent(revision)}`,
      { method: 'PUT', body: settings }
    );
    this.upsertRawSource(updated);
    return updated;
  }

  async deleteSource(name, revision) {
    const key = `${name}/${revision}`;
    await this.requestIngestion(
      `/sources/${encodeURIComponent(name)}/${encodeURIComponent(revision)}`,
      { method: 'DELETE' }
    );
    this.rawSources = this.rawSources.filter(s => `${s.name}/${s.revision}` !== key);
    if (S.explore && (S.explore.name === name && S.explore.revision === revision ||
        S.explore.metadataSource === key)) {
      S.explore = null;
    }
    if (S.add && S.add.name === name && S.add.revision === revision) S.add = null;
    return key;
  }

  runRawSource(name, revision) {
    return this.runRawTask(`Ingesting ${name}/${revision}`, () =>
      this.requestIngestion('/runs', { method: 'POST', body: { name, revision } }));
  }

  refreshRawRun(runId) {
    return this.runRawTask('Checking ingestion run', () =>
      this.requestIngestion('/runs/' + encodeURIComponent(runId)));
  }

  verifyRawSource(name, revision) {
    return this.runRawTask(`Verifying ${name}/${revision}`, () =>
      this.requestIngestion(`/sources/${encodeURIComponent(name)}/${encodeURIComponent(revision)}/verification`, { method: 'POST' }));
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
      // A new selection under batch delivery resizes the chunk to the whole selection,
      // unless the operator edited the size.
      if (confirm && this.delivery === 'batch' && !this.sizeEdited) {
        this.processingSize = result.selected_pairs || 1;
      }
    });
  }
}

const pipeline = new Pipeline();

// One card per imported file, with its first questions. The selected card supplies the filters and the statistics. The last card adds a file.
function renderSourceCards(mode) {
  const cards = pipeline.datasets.map(d => {
    const split = SPLITS.filter(([key]) => d.splits[key]).map(([key, label, colour]) =>
      `<span title="${fmt(d.splits[key])} ${label}" style="flex:${d.splits[key]};background:var(${colour})"></span>`).join('');
    const name = sourceName(d.dataset_id);
    const card = square(`<span title="${esc(d.dataset_id)}"><i class="ph ph-file"></i> ${esc(name)}</span>`,
      d.sample_pairs.map((pair, i) => `<span class="sq-q"><b>${i + 1}</b><span>${esc(pair.question_english)}<small>${esc(sentence(`${pair.crop}, ${pair.disease}`))}</small></span></span>`).join(''),
      `${fmt(d.total_pairs)} samples<span class="bar thin" aria-hidden="true">${split}</span>`,
      `type="button" data-act="sample_source" data-id="${esc(d.dataset_id)}" aria-pressed="${d.dataset_id === pipeline.options?.dataset_id}"`);
    if (mode) return card;
    return `<div class="source-card-wrap">${card}<div class="source-card-actions">
      <button type="button" class="btn sm" data-act="dataset_rename" data-id="dataset-rename-${esc(d.dataset_id)}" data-key="${esc(d.dataset_id)}" aria-label="Rename ${esc(name)}">Rename</button>
      <button type="button" class="btn sm danger" data-act="dataset_delete" data-id="dataset-delete-${esc(d.dataset_id)}" data-key="${esc(d.dataset_id)}" aria-label="Delete ${esc(name)}">Delete</button>
    </div></div>`;
  }).join('');
  return `<div class="sqs">${cards}<label class="sq add"><i class="ph ph-plus"></i>Import Parquet<input class="sr" type="file" accept=".parquet" data-change="sample_upload" ${pipeline.pending ? 'disabled' : ''}></label></div>`;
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
  return `<div class="statistics">
    <section><h3>Samples by split</h3>${donut(splits, 'samples')}
      <ul class="keys">${splits.map(([label, n, colour]) => `<li class="key" ${n ? '' : 'data-zero'}><i class="sw" style="background:var(${colour})"></i><span>${label}</span><b>${fmt(n)}</b></li>`).join('')}</ul>
      ${held ? `<p class="hint">${fmt(held)} held samples are not available.</p>` : ''}</section>
    ${renderCoverage(sourceFindings(classStats(samples, [])), false)}
    ${shareBars('Crops', countBy('crop'), 6)}
    ${shareBars('Diseases', countBy('disease'), 6)}
    ${shareBars('Question type', countBy('question_type'))}
  </div>`;
}

function renderFilters(dataset) {
  const o = pipeline.options;
  const chips = (key, label, values) => values.length ? `<div class="field">${label}<div class="chips">
    ${values.map(value => `<button type="button" class="chip" data-act="sample_filter" data-key="${key}"
      data-id="${esc(value)}" aria-pressed="${o[key].includes(value)}">${esc(sentence(value))}</button>`).join('')}</div></div>` : '';
  return card('Selection', `<form class="add-form" data-submit="sample_preview">
    <span class="hint">The filters show the values in this source. An empty filter includes all values.</span>
    ${chips('splits', 'Splits', SPLITS.map(([split]) => split).filter(split => split !== 'held' && dataset.splits[split]))}
    ${chips('crops', 'Crops', dataset.crops)}
    ${chips('question_types', 'Question types', dataset.question_types)}
    <div class="row"><label class="field">Method<select class="input" name="method" data-change="sample_method">
      ${['random', 'stratified', 'all'].map(m => opt(m, o.method, sentence(m))).join('')}</select></label>
    ${o.method === 'all' ? '' : `<label class="field">Sample size<input class="input" name="sample_size" type="number" required min="1" value="${esc(o.sample_size)}" data-input="sample_number"></label>`}
    <label class="field">Seed<input class="input" name="seed" type="number" min="0" required value="${esc(o.seed)}" data-input="sample_number"></label>
    <button class="btn primary" ${dataset.eligible_pairs ? '' : 'disabled'}>Preview sample</button>
    ${o.method === 'all' ? '' : `<button type="button" class="btn" data-act="sample_shuffle" title="Use a new seed" ${dataset.eligible_pairs ? '' : 'disabled'}><i class="ph ph-shuffle"></i>Shuffle</button>`}</div>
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
      ${route() !== 'dryrun' ? '<button class="btn" data-go="dryrun">Trial run</button>' : ''}
      ${route() !== 'newbatch' ? newBatchButton() : ''}</div>` :
      `<button class="btn primary" data-act="sample_confirm" ${p.selected_pairs ? '' : 'disabled'}>Confirm selection</button>`}`);
}

// The viewer stays outside the page, so a new render of the page does not close it.
class SourceViewer {
  size = 10;
  mode = 'reader';
  cache = {};
  dialog = document.createElement('dialog');

  constructor() {
    this.dialog.className = 'viewer';
    this.dialog.setAttribute('aria-labelledby', 'viewer-title');
    this.dialog.addEventListener('click', e => { if (e.target === this.dialog) this.dialog.close(); });
    // The page replaced the card after the click, so the browser cannot return the focus to it.
    this.dialog.addEventListener('close', () => document.querySelector('.sq[aria-pressed="true"]')?.focus());
    document.body.append(this.dialog);
  }

  open(dataset) {
    this.dataset = dataset;
    this.pages = Math.ceil(dataset.total_pairs / this.size);
    this.cache = {};
    this.dialog.innerHTML = `<div class="viewer-w">
      <header><h2 id="viewer-title">${esc(sourceName(dataset.dataset_id))}</h2>${idText(dataset.dataset_id, 'dataset ID')}
        <div class="viewer-toggle" role="group" aria-label="View mode">
          <button class="ib" data-act="viewer_mode" data-mode="reader" aria-label="Reader view" aria-pressed="${this.mode === 'reader'}" title="Reader view"><i class="ph ph-text-align-left"></i></button>
          <button class="ib" data-act="viewer_mode" data-mode="table" aria-label="Table view" aria-pressed="${this.mode === 'table'}" title="Table view"><i class="ph ph-table"></i></button>
        </div>
        <button class="ib" data-act="viewer_close" aria-label="Close"><i class="ph ph-x"></i></button></header>
      <div class="viewer-b" tabindex="0"></div>
      <footer><span>${fmt(dataset.total_pairs)} samples</span><button class="ib" data-act="viewer_turn" data-step="-1" aria-label="Previous page"><i class="ph ph-caret-left"></i></button>
        <span role="status"></span><button class="ib" data-act="viewer_turn" data-step="1" aria-label="Next page"><i class="ph ph-caret-right"></i></button></footer></div>`;
    this.dialog.showModal();
    this.show(0);
  }

  async show(page) {
    const { dataset, dialog, cache } = this;
    this.page = page;
    dialog.querySelector('[role="status"]').textContent = `Page ${fmt(page + 1)} of ${fmt(this.pages)}`;
    const [previous, next] = dialog.querySelectorAll('[data-act="viewer_turn"]');
    previous.disabled = page === 0;
    next.disabled = page + 1 >= this.pages;
    let pairs = cache[page];
    if (!pairs) {
      try {
        pairs = await pipeline.request(`/datasets/${dataset.dataset_id}/pairs?offset=${page * this.size}&limit=${this.size}`);
      } catch (error) {
        // A slow error must not replace a page that the user opened later.
        if (this.dataset !== dataset || this.page !== page) return;
        const body = dialog.querySelector('.viewer-b');
        body.innerHTML = `<p role="alert" class="msg">${esc(error.message)}</p>`;
        return;
      }
      // A slow answer must not replace a page or dataset that the user opened later.
      if (this.dataset !== dataset || this.page !== page) return;
      cache[page] = pairs;
    }
    this.render(pairs, page);
  }

  render(pairs, page) {
    const body = this.dialog.querySelector('.viewer-b');
    if (this.mode === 'table') {
      body.innerHTML = this.renderTable(pairs, page);
    } else {
      body.innerHTML = pairs.map((pair, i) => `<article><small><b>${fmt(page * this.size + i + 1)}</b><span>${esc(pair.pair_id)}</span></small><h3>${esc(pair.question_english)}</h3><p>${esc(pair.answer_english)}</p>
        <small>${[`${pair.crop}, ${pair.disease}`, pair.question_type, pair.split].map(text => `<span>${esc(sentence(text))}</span>`).join('')}</small></article>`).join('');
    }
    body.scrollTop = 0;
  }

  renderTable(pairs, page) {
    const heads = [['#', 'num'], 'Pair ID', 'Question', 'Answer', 'Crop', 'Disease', 'Question type', 'Split'];
    const rows = pairs.map((pair, i) => `<tr>
      <td class="num muted">${fmt(page * this.size + i + 1)}</td>
      <td class="id" title="${esc(pair.pair_id)}">${esc(compactId(pair.pair_id))}</td>
      <td>${esc(pair.question_english)}</td>
      <td>${esc(pair.answer_english)}</td>
      <td>${esc(sentence(pair.crop))}</td>
      <td>${esc(sentence(pair.disease))}</td>
      <td>${esc(sentence(pair.question_type))}</td>
      <td class="one-line">${esc(sentence(pair.split))}</td>
    </tr>`).join('');
    return table(heads, rows, { cls: 'viewer-table', empty: 'No pairs on this page.' });
  }

  setMode(mode) {
    this.mode = mode;
    this.dialog.querySelectorAll('[data-act="viewer_mode"]').forEach(btn => {
      btn.setAttribute('aria-pressed', btn.dataset.mode === mode);
    });
    const pairs = this.cache[this.page];
    if (pairs) this.render(pairs, this.page);
  }
}
const viewer = new SourceViewer();

function ingestionBadge(state) {
  return status(state.replaceAll('_', ' '));
}

class ManifestViewer {
  dialog = document.createElement('dialog');

  constructor() {
    this.dialog.className = 'manifest-viewer';
    this.dialog.setAttribute('aria-labelledby', 'manifest-title');
    this.dialog.addEventListener('click', e => { if (e.target === this.dialog) this.dialog.close(); });
    document.body.append(this.dialog);
  }

  async open(name, revision) {
    this.dialog.innerHTML = `<div class="viewer-w">
      <header><h2 id="manifest-title">Manifest: ${esc(name)} / ${esc(revision)}</h2><button class="ib" data-act="manifest_close" aria-label="Close"><i class="ph ph-x"></i></button></header>
      <div class="viewer-b" tabindex="0"><p class="muted">Loading manifest...</p></div>
      <footer><span>${esc(name)}/${esc(revision)}</span></footer></div>`;
    this.dialog.showModal();
    const body = this.dialog.querySelector('.viewer-b');
    try {
      const data = await pipeline.requestIngestion(`/sources/${encodeURIComponent(name)}/${encodeURIComponent(revision)}/manifest`);
      body.innerHTML = `<pre class="call raw-manifest">${esc(JSON.stringify(data, null, 2))}</pre>`;
    } catch (error) {
      body.innerHTML = `<p role="alert" class="msg">${esc(error.message)}</p>`;
    }
  }
}
const manifestViewer = new ManifestViewer();

// One dialog for rename, edit and delete confirmations. It lives outside #page so a
// global render never destroys it or interrupts Vietnamese IME composition.
// Inputs are uncontrolled: their values are read on submit, never on input.
class SourceDialog {
  dialog = document.createElement('dialog');
  busy = false;

  constructor() {
    this.dialog.className = 'source-dialog';
    this.dialog.addEventListener('cancel', e => {
      // Escape closes only when no request is in flight.
      if (this.busy) e.preventDefault();
    });
    // Escape closes the dialog without close(), so the event restores the focus for every path.
    this.dialog.addEventListener('close', () => this.restoreFocus());
    // Backdrop clicks never close: the operator must choose Cancel or confirm.
    document.body.append(this.dialog);
  }

  open({ heading, body, fields = '', submitLabel, danger = false, focusCancel = false, openerId, onSubmit }) {
    this.openerId = openerId;
    this.onSubmit = onSubmit;
    this.busy = false;
    this.dialog.innerHTML = `<form class="source-dialog-form" method="dialog">
      <h2>${esc(heading)}</h2>
      ${body ? `<p>${body}</p>` : ''}
      ${fields}
      <p role="alert" class="msg" hidden></p>
      <div class="row">
        <button type="button" class="btn" data-dialog="cancel">Cancel</button>
        <button type="submit" class="btn ${danger ? 'danger' : 'primary'}">${esc(submitLabel)}</button>
      </div>
    </form>`;
    const form = this.dialog.querySelector('form');
    form.querySelector('[data-dialog="cancel"]').addEventListener('click', () => this.dialog.close());
    form.addEventListener('submit', async e => {
      e.preventDefault();
      if (this.busy) return;
      this.busy = true;
      const alert = form.querySelector('[role="alert"]');
      alert.hidden = true;
      form.querySelectorAll('button, input, textarea, select').forEach(el => el.disabled = true);
      try {
        await this.onSubmit(form);
        this.dialog.close();
      } catch (error) {
        alert.textContent = error.message;
        alert.hidden = false;
      } finally {
        this.busy = false;
        form.querySelectorAll('button, input, textarea, select').forEach(el => el.disabled = false);
      }
    });
    this.dialog.showModal();
    const target = focusCancel
      ? form.querySelector('[data-dialog="cancel"]')
      : form.querySelector('input, textarea, select') || form.querySelector('[data-dialog="cancel"]');
    target?.focus();
  }

  // The opener is gone after a delete. The heading of its section then takes the focus.
  restoreFocus() {
    const section = this.openerId.startsWith('dataset-') ? '.curated-sources-section' : '.raw-sources-section';
    const opener = document.querySelector(`[data-id="${CSS.escape(this.openerId)}"]`);
    (opener || document.querySelector(`${section} h2`))?.focus();
  }
}
const sourceDialog = new SourceDialog();

function renderRawSources() {
  const rows = pipeline.rawSources.map(s => {
    const id = `${s.name}/${s.revision}`;
    const issues = Array.isArray(s.issues) && s.issues.length
      ? `<ul class="raw-issues">${s.issues.map(item => `<li>${esc(item)}</li>`).join('')}</ul>`
      : '';
    const verificationIssues = Array.isArray(s.verification_issues) && s.verification_issues.length
      ? `<ul class="raw-issues">${s.verification_issues.map(item => `<li>${esc(item)}</li>`).join('')}</ul>`
      : '';
    const canRun = s.status === 'READY' || s.status === 'FAILED';
    const canVerify = s.status === 'INGESTED' && (s.image_count ?? 0) > 0;
    const fileCount = s.file_count ?? s.uploads?.length ?? 0;
    const busy = !!pipeline.rawPending;
    const meta = [s.license, s.train_only ? 'Train only' : '', s.provenance].filter(Boolean).join(' · ');
    return `<tr data-raw-source="${esc(id)}">
      <td><b>${esc(s.name)}</b> <span class="pill">${esc(s.revision)}</span>${meta ? `<div class="small muted">${esc(meta)}</div>` : ''}${s.notes ? `<div class="small muted source-notes">${esc(s.notes)}</div>` : ''}</td>
      <td class="num"><b>${fmt(fileCount)}</b> ${fileCount === 1 ? 'file' : 'files'}${s.image_count ? `<div class="small muted">${fmt(s.image_count)} images</div>` : ''}</td>
      <td>${ingestionBadge(s.status)}${issues}</td>
      <td>${ingestionBadge(s.verification_status || 'NOT_REQUESTED')}${verificationIssues}</td>
      <td class="one-line"><div class="row tight">
        ${s.status === 'INGESTED' ? `<button type="button" class="btn sm primary" data-act="raw_explore" data-name="${esc(s.name)}" data-rev="${esc(s.revision)}" ${busy ? 'disabled' : ''}>Explore</button>` : ''}
        ${canRun ? `<button type="button" class="btn sm primary" data-act="raw_run" data-name="${esc(s.name)}" data-rev="${esc(s.revision)}" ${busy ? 'disabled' : ''}>${s.status === 'FAILED' ? 'Retry' : 'Ingest'}</button>` : ''}
        ${s.status === 'INGESTING' && s.run_id ? `<button type="button" class="btn sm" data-act="raw_poll" data-id="${esc(s.run_id)}" ${busy ? 'disabled' : ''}>Refresh</button>` : ''}
        ${canVerify ? `<button type="button" class="btn sm" data-act="raw_verify" data-name="${esc(s.name)}" data-rev="${esc(s.revision)}" ${busy ? 'disabled' : ''}>Verify</button>` : ''}
        ${s.status === 'INGESTED' ? `<button type="button" class="btn sm" data-act="raw_manifest" data-name="${esc(s.name)}" data-rev="${esc(s.revision)}" ${busy ? 'disabled' : ''}>Manifest</button>` : ''}
        <button type="button" class="btn sm" data-act="source_edit" data-id="source-edit-${esc(id)}" data-key="${esc(id)}" aria-label="Edit ${esc(id)}" ${busy ? 'disabled' : ''}>Edit</button>
        <button type="button" class="btn sm danger" data-act="source_delete" data-id="source-delete-${esc(id)}" data-key="${esc(id)}" aria-label="Delete ${esc(id)}" ${busy ? 'disabled' : ''}>Delete</button>
      </div></td>
    </tr>`;
  }).join('');
  const notice = pipeline.rawError ? `<p role="alert" class="msg">${esc(pipeline.rawError)}</p>`
    : pipeline.rawPending ? `<span role="status" class="small muted">${esc(pipeline.rawPending)}</span>` : '';
  return `<section class="raw-sources-section" id="raw-sources">
    <div class="head"><h2 tabindex="-1">Raw sources</h2><button type="button" class="btn primary sm" data-act="raw_new"><i class="ph ph-plus"></i>Add raw source</button></div>
    ${notice}
    ${table(['Source', ['Files', 'num'], 'Status', 'Verification', 'Actions'], rows, { cls: 'raw-table', id: 'raw-sources-body', empty: 'No raw sources yet. Add a raw source to start ingestion.' })}
  </section>`;
}

ACTIONS.sample_source = el => {
  const dataset = pipeline.datasets.find(d => d.dataset_id === el.dataset.id);
  // The selected source keeps its filters and its sample.
  if (dataset.dataset_id !== pipeline.options?.dataset_id) pipeline.choose(dataset);
  viewer.open(dataset);
};
ACTIONS.dataset_rename = el => {
  const dataset = pipeline.datasets.find(d => d.dataset_id === el.dataset.key);
  if (!dataset) return;
  const name = sourceName(dataset.dataset_id);
  sourceDialog.open({
    heading: 'Rename dataset',
    fields: `<label class="field"><span>Name</span>
      <input class="input" name="name" value="${esc(dataset.name || '')}" required maxlength="120"></label>`,
    submitLabel: 'Save',
    openerId: el.dataset.id,
    onSubmit: async form => {
      await pipeline.renameDataset(dataset.dataset_id, form.elements.name.value);
      if (route() === 'sources') await pipeline.loadSources();
      else render();
    }
  });
};
ACTIONS.dataset_delete = el => {
  const dataset = pipeline.datasets.find(d => d.dataset_id === el.dataset.key);
  if (!dataset) return;
  const name = sourceName(dataset.dataset_id);
  sourceDialog.open({
    heading: 'Delete dataset',
    body: `Delete ${esc(name)}? This hides the dataset. Its files stay on disk, and the runs that used it keep working. The cleanup command removes the files later.`,
    submitLabel: 'Delete',
    danger: true,
    focusCancel: true,
    openerId: el.dataset.id,
    onSubmit: async () => {
      await pipeline.deleteDataset(dataset.dataset_id);
      if (route() === 'sources') await pipeline.loadSources();
      else render();
    }
  });
};
ACTIONS.source_edit = el => {
  const [name, revision] = el.dataset.key.split('/');
  const source = pipeline.rawSources.find(s => s.name === name && s.revision === revision);
  if (!source) return;
  sourceDialog.open({
    heading: 'Edit source details',
    fields: `<label class="field"><span>License</span>
        <input class="input" name="license" list="dialog-license-list" value="${esc(source.license || '')}">
        <datalist id="dialog-license-list">${LICENSE_SUGGESTIONS.map(l => `<option value="${esc(l)}"></option>`).join('')}</datalist></label>
      <label class="field"><span>Provenance</span>
        <input class="input" name="provenance" value="${esc(source.provenance || '')}"></label>
      <label class="field"><span>Notes</span>
        <textarea class="input" name="notes" rows="3" maxlength="2000">${esc(source.notes || '')}</textarea></label>
      <span class="hint">The Bronze manifest keeps the original values.</span>`,
    submitLabel: 'Save',
    openerId: el.dataset.id,
    onSubmit: async form => {
      const settings = {
        upload_ids: source.upload_ids,
        source_type: source.source_type,
        license: form.elements.license.value || null,
        provenance: form.elements.provenance.value || null,
        notes: form.elements.notes.value || null,
        image_source: source.image_source || null,
        train_only: source.train_only,
        image_verification: source.image_verification
      };
      await pipeline.updateSource(name, revision, settings);
      if (route() === 'sources') await pipeline.loadSources();
      else render();
    }
  });
};
ACTIONS.source_delete = el => {
  const [name, revision] = el.dataset.key.split('/');
  sourceDialog.open({
    heading: 'Delete source',
    body: `Delete ${esc(name)}/${esc(revision)}? This also deletes its original files and Silver results. You cannot undo this action.`,
    submitLabel: 'Delete',
    danger: true,
    focusCancel: true,
    openerId: el.dataset.id,
    onSubmit: async () => {
      await pipeline.deleteSource(name, revision);
      if (route() === 'sources') await pipeline.loadSources();
      else render();
    }
  });
};
ACTIONS.viewer_close = () => viewer.dialog.close();
ACTIONS.viewer_turn = el => viewer.show(viewer.page + Number(el.dataset.step));
ACTIONS.viewer_mode = el => viewer.setMode(el.dataset.mode);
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
// The same seed always gives the same sample, so a new sample needs a new seed.
ACTIONS.sample_shuffle = el => {
  const { seed } = el.form.elements;
  seed.value = pipeline.options.seed = Math.floor(Math.random() * 10000);
  el.form.requestSubmit();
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
ACTIONS.manifest_close = () => manifestViewer.dialog.close();
ACTIONS.raw_manifest = el => manifestViewer.open(el.dataset.name, el.dataset.rev);
ACTIONS.raw_run = el => pipeline.runRawSource(el.dataset.name, el.dataset.rev);
ACTIONS.raw_poll = el => pipeline.refreshRawRun(el.dataset.id);
ACTIONS.raw_verify = el => pipeline.verifyRawSource(el.dataset.name, el.dataset.rev);
// An older cached console can load the Sources list without the matching ingestion screens.
function reloadRawScreen(route) {
  const url = new URL(location.href);
  url.searchParams.set('v', Date.now());
  url.hash = '/' + route;
  location.assign(url);
}

ACTIONS.raw_new = () => {
  if (typeof newRawDraft !== 'function') return reloadRawScreen('addsource');
  S.add = newRawDraft();
  go('addsource');
};
ACTIONS.raw_explore = el => {
  const { name, rev } = el.dataset;
  if (typeof openExplorer !== 'function') {
    return reloadRawScreen(`explore?name=${encodeURIComponent(name)}&revision=${encodeURIComponent(rev)}`);
  }
  openExplorer(name, rev);
};

function createSelectionScreen(title, mode) {
  return {
    title,
    panes: true,
    mount(page, first) { if (first) pipeline.loadSources(); },
    unmount() { pipeline.stop(); },
    render() {
      const dataset = pipeline.datasets.find(d => d.dataset_id === pipeline.options?.dataset_id);
      const list = `${head(title, '', refreshButton('sm', 'sample_reload', !!pipeline.pending))}
        ${pipeline.notice()}${renderModeNotice(mode)}
        ${!mode ? renderRawSources() : ''}
        <section class="curated-sources-section" id="curated-sources">
          ${!mode ? '<h2 tabindex="-1">Curated datasets</h2>' : ''}
          <fieldset class="pipeline-form" ${pipeline.pending ? 'disabled' : ''}>
            ${renderSourceCards(mode)}
            ${dataset ? renderFilters(dataset) : ''}
            <div id="sample-result">${renderSample()}${mode && pipeline.selection ? renderLaunch(mode) : ''}</div>
          </fieldset>
        </section>`;
      return pane(title, list) + (dataset ? pane('Statistics', renderSourceStatistics(dataset), '', 'p-side') : '');
    }
  };
}

SCREENS.sources = createSelectionScreen('Sources');
SCREENS.dryrun = createSelectionScreen('Trial run', 'dry_run');
