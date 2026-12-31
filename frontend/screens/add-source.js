// ================= Raw Data Ingestion: Bronze ingest & Explorer =================
const LICENSE_SUGGESTIONS = ['CC BY 4.0', 'CC BY-SA 4.0', 'CC BY-NC 4.0', 'MIT', 'Apache-2.0', 'Proprietary'];
const ALLOWED_RAW_EXT = /\.(csv|json|jsonl|parquet|jpe?g|png|webp|zip)$/i;
const VALID_RAW_ID = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}$/;

function newRawDraft() {
  return {
    name: '',
    revision: 'v1',
    license: '',
    provenance: '',
    notes: '',
    train_only: false,
    pendingFiles: [],
    uploads: [],
    busy: '',
    error: ''
  };
}

const rawDraft = () => (S.add ||= newRawDraft());
const fileSize = (bytes) => (!bytes ? '' : bytes < 1e6 ? `${fmt(Math.ceil(bytes / 1e3))} KB` : bytes < 1e9 ? `${(bytes / 1e6).toFixed(1)} MB` : `${(bytes / 1e9).toFixed(1)} GB`);
const statCell = (value, label) => `<div class="stat"><b>${value}</b><span>${label}</span></div>`;

function inferSourceName(filename) {
  const stem = String(filename || '').replace(/\.[^.]+$/, '');
  const cleaned = stem.replace(/[^a-zA-Z0-9_.-]+/g, '_').replace(/^[^a-zA-Z0-9]+/, '').slice(0, 120);
  return cleaned || '';
}

function rawFormError(d) {
  if (!d.name.trim()) return 'Enter a source name.';
  if (!d.revision.trim()) return 'Enter a revision.';
  if (!VALID_RAW_ID.test(d.name.trim()) || !VALID_RAW_ID.test(d.revision.trim())) {
    return 'Start each name and revision with a letter or digit. Use up to 120 letters, digits, dots, underscores or hyphens.';
  }
  if (!d.uploads.length && !d.pendingFiles.length) return 'Add at least one file to ingest.';
  const names = [...d.pendingFiles.map((f) => f.name), ...d.uploads.map((u) => u.filename)];
  if (new Set(names.map(name => name.toLowerCase())).size !== names.length) return 'Use a different name for each file.';
  const invalid = names.find((n) => !ALLOWED_RAW_EXT.test(n));
  if (invalid) return `Unsupported file format: ${invalid}. Use CSV, JSON, JSONL, Parquet, JPEG, PNG, WebP or ZIP.`;
  return '';
}

function apiErrorMessage(error) {
  return error instanceof TypeError ? `Cannot connect to the ingestion API at ${SERVER}.` : error.message;
}

async function ingestToBronze() {
  const d = rawDraft();
  const err = rawFormError(d);
  if (err) {
    d.error = err;
    render();
    return;
  }
  d.error = '';
  d.busy = 'Uploading files';
  render();
  try {
    const remaining = [...d.pendingFiles];
    for (let i = 0; i < remaining.length; i++) {
      const file = remaining[i];
      d.busy = `Uploading ${file.name} (${i + 1}/${remaining.length})`;
      render();
      const uploaded = await pipeline.requestIngestion('/uploads?filename=' + encodeURIComponent(file.name), {
        method: 'POST',
        body: file
      });
      d.uploads = [...d.uploads, uploaded];
      d.pendingFiles = remaining.slice(i + 1);
    }

    const name = d.name.trim();
    const revision = d.revision.trim();
    const payload = {
      upload_ids: d.uploads.map((u) => u.upload_id),
      license: d.license.trim(),
      train_only: !!d.train_only
    };
    if (d.provenance.trim()) payload.provenance = d.provenance.trim();
    if (d.notes.trim()) payload.notes = d.notes.trim();

    d.busy = 'Registering source';
    render();
    const registered = await pipeline.requestIngestion(`/sources/${encodeURIComponent(name)}/${encodeURIComponent(revision)}`, {
      method: 'PUT',
      body: payload
    });
    pipeline.upsertRawSource(registered);

    d.busy = 'Ingesting to Bronze';
    render();
    const updated = await pipeline.requestIngestion('/runs', {
      method: 'POST',
      body: { name, revision }
    });
    pipeline.upsertRawSource(updated);

    if (updated.status === 'INGESTED') {
      if (S.add === d) S.add = newRawDraft();
      openExplorer(updated.name, updated.revision);
    } else {
      d.error = updated.issues.join(' ') || 'Ingestion did not complete. Retry from Sources.';
    }
  } catch (error) {
    d.error = apiErrorMessage(error);
  } finally {
    d.busy = '';
    render();
  }
}

// ---------- Add raw source actions ----------
ACTIONS.as_text = (el) => {
  const d = rawDraft();
  d[el.dataset.key] = el.value;
};
ACTIONS.as_check = (el) => {
  const d = rawDraft();
  d[el.dataset.key] = el.checked;
};
function addPickedFiles(el) {
  if (!el.files.length) return;
  const d = rawDraft();
  const added = [...el.files];
  d.pendingFiles = [...d.pendingFiles, ...added];
  if (!d.name.trim() && added[0]) {
    d.name = inferSourceName(added[0].name);
  }
  render();
}
ACTIONS.as_remove_pending = (el) => {
  const d = rawDraft();
  const idx = Number(el.dataset.id);
  d.pendingFiles = d.pendingFiles.filter((_, i) => i !== idx);
};
ACTIONS.as_remove_upload = (el) => {
  const d = rawDraft();
  d.uploads = d.uploads.filter((u) => u.upload_id !== el.dataset.id);
};
ACTIONS.as_ingest_bronze = ingestToBronze;

function renderFileList(d) {
  const uploaded = d.uploads.map((u) => `<li><span><i class="ph ph-check-circle"></i> <b>${esc(u.filename)}</b>${u.size ? ` <span class="muted">${fileSize(u.size)}</span>` : ''}</span>
    <button type="button" class="linkbtn" data-act="as_remove_upload" data-id="${esc(u.upload_id)}">Remove</button></li>`).join('');
  const pending = d.pendingFiles.map((f, i) => `<li><span><i class="ph ph-file"></i> <b>${esc(f.name)}</b> <span class="muted">${fileSize(f.size)} (pending)</span></span>
    <button type="button" class="linkbtn" data-act="as_remove_pending" data-id="${i}">Remove</button></li>`).join('');
  if (!uploaded && !pending) return '';
  return `<ul class="raw-files">${uploaded}${pending}</ul>`;
}

SCREENS.addsource = {
  title: 'Add raw source',
  parent: ['sources', 'Sources'],
  // A redraw can replace the input while the file dialog is open. Its own listener still gets the files.
  mount(page) {
    page.querySelector('input[type="file"]').addEventListener('change', (e) => addPickedFiles(e.target));
  },
  render() {
    const d = rawDraft();
    const err = rawFormError(d);
    const notice = d.error ? `<p role="alert" class="msg">${esc(d.error)}</p>`
      : d.busy ? `<span role="status" class="small muted">${esc(d.busy)}</span>` : '';
    const title = d.name.trim() ? `${esc(d.name.trim())} / ${esc(d.revision.trim() || 'v1')}` : 'Add raw source';

    return `${head(title, 'Store original files in Bronze first. Profile tables and map columns after ingestion.', `<div class="row">
        <button type="button" class="btn ghost" data-go="sources">Back to Sources</button>
      </div>`)}
      ${notice}
      <fieldset class="add-step" ${d.busy ? 'disabled' : ''}>
        <form class="add-form raw-form" data-submit="as_ingest_bronze">
          <div class="grid g2">
            <label class="field"><span>Name <span class="req">*</span></span>
              <input class="input" name="name" data-input="as_text" data-live data-key="name" value="${esc(d.name)}" placeholder="plantdoc_qa" required>
            </label>
            <label class="field"><span>Revision <span class="req">*</span></span>
              <input class="input" name="revision" data-input="as_text" data-live data-key="revision" value="${esc(d.revision)}" placeholder="v1" required>
            </label>
          </div>

          <div class="grid g2">
            <label class="field"><span>License (optional)</span>
              <input class="input" name="license" list="raw-license-list" data-input="as_text" data-live data-key="license" value="${esc(d.license)}" placeholder="CC BY 4.0">
              <datalist id="raw-license-list">${LICENSE_SUGGESTIONS.map((l) => `<option value="${esc(l)}"></option>`).join('')}</datalist>
            </label>
            <label class="field"><span>Provenance (optional)</span>
              <input class="input" name="provenance" data-input="as_text" data-live data-key="provenance" value="${esc(d.provenance)}" placeholder="Field survey 2026 or URL">
            </label>
          </div>

          <div class="field">
            <label class="field"><span>Notes (optional)</span>
              <textarea class="input" name="notes" rows="2" maxlength="2000" data-input="as_text" data-live data-key="notes" placeholder="Context for the operator">${esc(d.notes)}</textarea>
            </label>
          </div>

          <div class="field">
            <label class="check"><input type="checkbox" name="train_only" data-change="as_check" data-key="train_only" ${d.train_only ? 'checked' : ''}> Train only</label>
          </div>

          <div class="field"><span>Files (CSV, JSON, JSONL, Parquet, JPEG, PNG, WebP, ZIP) <span class="req">*</span></span>
            <label class="drop">
              <input type="file" multiple accept=".csv,.json,.jsonl,.parquet,.jpg,.jpeg,.png,.webp,.zip" aria-label="Files to upload">
              <i class="ph ph-upload-simple"></i>
              <b>Select files or drop them here</b>
              <span class="hint">Mix tables, photos and image ZIPs in any combination.</span>
            </label>
            ${renderFileList(d)}
            ${err ? `<span class="hint">${esc(err)}</span>` : ''}
          </div>

          <div class="row">
            <button type="submit" class="btn primary steady" ${err || d.busy ? 'disabled' : ''}>Ingest to Bronze</button>
          </div>
        </form>
      </fieldset>`;
  }
};

// ================= Bronze Explorer: Profile, Silver, Curate =================
function sourceKey(name, revision) {
  return `${name}/${revision}`;
}

function sourceBase(name, revision) {
  return `/sources/${encodeURIComponent(name)}/${encodeURIComponent(revision)}`;
}

function newExploreState(name = '', revision = '') {
  return {
    name,
    revision,
    profile: null,
    metadataSource: sourceKey(name, revision),
    metadataProfile: null,
    metadataBusy: false,
    metadataError: '',
    sources: [],
    silverRuns: [],
    activeRunId: '',
    qaTable: '',
    qaColumns: {},
    qaKey: '',
    metaTable: '',
    metaColumns: {},
    metadataKey: '',
    curateLicense: '',
    rightsConfirmed: false,
    busy: '',
    error: '',
    metadataRequest: 0
  };
}

const exploreState = () => (S.explore ||= newExploreState());
const currentSourceKey = (st) => sourceKey(st.name, st.revision);
const profileTables = (profile) => (profile?.tables || []).filter((table) => !table.error);
const findTable = (profile, filename) => (profile?.tables || []).find((table) => table.filename === filename);

function chooseQaTable(st, filename) {
  st.qaTable = filename;
  st.qaColumns = { ...findTable(st.profile, filename)?.suggestions };
  st.qaKey = st.qaColumns.image_id || '';
  if (st.metadataSource === currentSourceKey(st) && st.metaTable === filename) chooseMetadataTable(st, '');
}

function chooseMetadataTable(st, filename) {
  st.metaTable = filename;
  st.metaColumns = { ...findTable(st.metadataProfile, filename)?.suggestions };
  st.metadataKey = st.metaColumns.image_id || '';
}

async function selectMetadataSource(st, key, run) {
  const request = ++st.metadataRequest;
  st.metadataSource = key;
  st.metadataError = '';
  st.metadataProfile = null;
  chooseMetadataTable(st, '');
  st.metadataBusy = true;
  try {
    const source = st.sources.find(s => sourceKey(s.name, s.revision) === key);
    if (!source) throw new Error(`Source ${key} is unavailable. Refresh the source list.`);
    const profile = key === currentSourceKey(st) ? st.profile
      : await pipeline.requestIngestion(sourceBase(source.name, source.revision) + '/profile');
    if (request !== st.metadataRequest) return;
    st.metadataProfile = profile;
    if (run?.metadata_table) {
      st.metaTable = run.metadata_table;
      st.metaColumns = { ...run.metadata_columns };
      st.metadataKey = run.metadata_key || st.metaColumns.image_id || '';
    }
  } catch (error) {
    if (request === st.metadataRequest) st.metadataError = apiErrorMessage(error);
  } finally {
    if (request === st.metadataRequest) {
      st.metadataBusy = false;
      if (S.explore === st) render();
    }
  }
}

function canBuildSilver(st) {
  if (st.busy || st.metadataBusy || st.metadataError || !st.qaTable) return false;
  if (!st.metaTable) return st.metadataSource === currentSourceKey(st);
  return !!(st.qaKey && st.metadataKey && findTable(st.metadataProfile, st.metaTable));
}

function openExplorer(name, revision) {
  const source = (pipeline.rawSources || []).find((s) => s.name === name && s.revision === revision);
  const st = newExploreState(name, revision);
  st.curateLicense = source?.license || '';
  S.explore = st;
  location.hash = `#/explore?name=${encodeURIComponent(name)}&revision=${encodeURIComponent(revision)}`;
}

function parseExploreHash() {
  const query = location.hash.split('?')[1] || '';
  const params = new URLSearchParams(query);
  return { name: params.get('name') || '', revision: params.get('revision') || '' };
}

async function loadExplorerData(name, revision) {
  const st = exploreState();
  st.error = '';
  st.busy = 'Loading Bronze profile';
  render();
  try {
    const base = sourceBase(name, revision);
    const [profile, silverRuns, sources] = await Promise.all([
      pipeline.requestIngestion(`${base}/profile`),
      pipeline.requestIngestion(`${base}/silver`),
      pipeline.requestIngestion('/sources')
    ]);
    if (st !== S.explore) return;
    st.profile = profile;
    st.silverRuns = silverRuns;
    st.sources = sources.filter(s => s.status === 'INGESTED');
    const source = st.sources.find(s => s.name === name && s.revision === revision);
    if (!st.curateLicense) st.curateLicense = source?.license || '';
    const tables = profileTables(profile);
    if (!st.qaTable) {
      const qa = tables.find(t => t.suggestions.question_text && t.suggestions.answer) || tables[0];
      chooseQaTable(st, qa?.filename || '');
    }
    if (!st.metadataProfile) await selectMetadataSource(st, st.metadataSource);
    if (!st.activeRunId && silverRuns.length) st.activeRunId = silverRuns[0].run_id;
  } catch (error) {
    st.error = apiErrorMessage(error);
  } finally {
    st.busy = '';
    if (st === S.explore) render();
  }
}

function cleanMapping(map) {
  const out = {};
  for (const [k, v] of Object.entries(map || {})) {
    if (v) out[k] = v;
  }
  return out;
}

async function runSilverTransform() {
  const st = exploreState();
  if (!canBuildSilver(st)) return;
  st.error = '';
  st.busy = 'Building Silver';
  render();
  try {
    const base = sourceBase(st.name, st.revision);
    const body = {
      table: st.qaTable,
      columns: cleanMapping(st.qaColumns)
    };
    if (st.metaTable) {
      body.metadata_table = st.metaTable;
      body.metadata_columns = cleanMapping(st.metaColumns);
      if (st.metadataSource !== currentSourceKey(st)) body.metadata_source = st.metadataSource;
      if (st.qaKey !== body.columns.image_id || st.metadataKey !== body.metadata_columns.image_id) {
        body.qa_key = st.qaKey;
        body.metadata_key = st.metadataKey;
      }
    }
    const result = await pipeline.requestIngestion(`${base}/silver`, { method: 'POST', body });
    st.silverRuns = [result, ...st.silverRuns.filter((r) => r.run_id !== result.run_id)];
    st.activeRunId = result.run_id;
    st.rightsConfirmed = false;
  } catch (error) {
    st.error = apiErrorMessage(error);
  } finally {
    st.busy = '';
    render();
    document.querySelector(st.error ? '#page [role=alert]' : '#silver-results')?.scrollIntoView();
  }
}

async function curateSilverRun() {
  const st = exploreState();
  const run = st.silverRuns.find((r) => r.run_id === st.activeRunId);
  if (!run) return;
  if (!st.curateLicense.trim()) {
    st.error = 'Enter a license before publishing Curated English.';
    render();
    return;
  }
  if (!st.rightsConfirmed) {
    st.error = 'Confirm usage rights before publishing Curated English.';
    render();
    return;
  }
  st.error = '';
  st.busy = 'Publishing curated dataset';
  render();
  try {
    const base = sourceBase(st.name, st.revision);
    const summary = await pipeline.requestIngestion(`${base}/curate`, {
      method: 'POST',
      body: {
        run_id: run.run_id,
        license: st.curateLicense.trim(),
        rights_confirmed: true
      }
    });
    st.silverRuns = st.silverRuns.map((r) => (r.run_id === run.run_id ? { ...r, dataset_id: summary.dataset_id, license: st.curateLicense.trim() } : r));
    pipeline.datasets = [summary, ...pipeline.datasets.filter((d) => d.dataset_id !== summary.dataset_id)];
    pipeline.choose(summary);
  } catch (error) {
    st.error = apiErrorMessage(error);
  } finally {
    st.busy = '';
    render();
    document.querySelector(st.error ? '#page [role=alert]' : '#silver-results .banner')?.scrollIntoView();
  }
}

// ---------- Explorer actions ----------
ACTIONS.ex_qa_source = el => {
  const source = exploreState().sources.find(s => sourceKey(s.name, s.revision) === el.value);
  if (source) location.hash = `#/explore?name=${encodeURIComponent(source.name)}&revision=${encodeURIComponent(source.revision)}`;
};
ACTIONS.ex_qa_table = el => chooseQaTable(exploreState(), el.value);
ACTIONS.ex_meta_source = el => selectMetadataSource(exploreState(), el.value);
ACTIONS.ex_meta_table = el => chooseMetadataTable(exploreState(), el.value);
ACTIONS.ex_qa_key = el => { exploreState().qaKey = el.value; };
ACTIONS.ex_meta_key = el => { exploreState().metadataKey = el.value; };
ACTIONS.ex_qa_col = (el) => {
  const st = exploreState();
  st.qaColumns = { ...st.qaColumns, [el.dataset.key]: el.value };
};
ACTIONS.ex_meta_col = (el) => {
  const st = exploreState();
  st.metaColumns = { ...st.metaColumns, [el.dataset.key]: el.value };
};
ACTIONS.ex_build_silver = runSilverTransform;
ACTIONS.ex_select_run = (el) => {
  const st = exploreState();
  st.activeRunId = el.dataset.id;
  st.rightsConfirmed = false;
};
ACTIONS.ex_remap_run = (el) => {
  const st = exploreState();
  const run = st.silverRuns.find((r) => r.run_id === el.dataset.id);
  if (!run) return;
  st.qaTable = run.table || '';
  st.qaColumns = { ...(run.columns || {}) };
  st.qaKey = run.qa_key || st.qaColumns.image_id || '';
  selectMetadataSource(st, run.metadata_source || currentSourceKey(st), run);
  st.error = '';
  requestAnimationFrame(() => document.getElementById('silver-builder')?.scrollIntoView());
};
ACTIONS.ex_open_dataset = el => {
  const dataset = pipeline.datasets.find(d => d.dataset_id === el.dataset.id);
  if (dataset) pipeline.choose(dataset);
  else pipeline.choose({ dataset_id: el.dataset.id, eligible_pairs: Number(el.dataset.count) });
  go('sources');
};
ACTIONS.ex_curate_license = (el) => {
  exploreState().curateLicense = el.value;
};
ACTIONS.ex_rights = (el) => {
  exploreState().rightsConfirmed = el.checked;
};
ACTIONS.ex_curate = curateSilverRun;
ACTIONS.ex_reload = () => {
  const st = exploreState();
  if (st.name && st.revision) loadExplorerData(st.name, st.revision);
};

// ---------- Explorer render helpers ----------
function renderTableProfile(tbl) {
  const cols = tbl.columns;
  const sample = tbl.sample || [];
  const warnings = tbl.warnings || [];
  const colRows = cols.map((c) => `<tr>
    <td><b>${esc(c.name)}</b></td>
    <td>${esc(c.type || '')}</td>
    <td class="num">${fmt(c.null_count ?? 0)}</td>
    <td class="num">${fmt(c.distinct_count ?? 0)}</td>
  </tr>`).join('');
  const sampleCols = cols.length ? cols.map((c) => c.name) : Object.keys(sample[0] || {});
  const sampleRows = sample.map((row) => `<tr>${sampleCols.map((k) => {
    const v = row[k];
    return `<td>${v === null || v === undefined ? '<span class="muted">null</span>' : esc(v)}</td>`;
  }).join('')}</tr>`).join('');

  const meta = `${fmt(tbl.row_count ?? 0)} rows · ${fmt(cols.length)} columns${warnings.length ? ` · ${fmt(warnings.length)} warnings` : ''}`;
  const body = tbl.error
    ? `<div class="banner bad"><b>Profile error:</b> ${esc(tbl.error)}</div>`
    : `${warnings.length ? `<div class="banner info"><b>Warnings</b><ul class="raw-warnings">${warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></div>` : ''}
      ${table(['Column', 'Type', ['Nulls', 'num'], ['Distinct', 'num']], colRows, { empty: 'No columns detected.' })}
      ${sampleCols.length ? `<details class="explore-sample"><summary>Sample rows (${fmt(sample.length)})</summary>
        ${table(sampleCols.map((c) => esc(c)), sampleRows, { empty: 'No sample rows.' })}
      </details>` : ''}`;
  return card(esc(tbl.filename), body, `<span class="small muted">${meta}</span>`, false);
}

function renderMappingTable(tbl, fields, mapping, actionName, ariaPrefix) {
  const cols = tbl.columns.map(column => column.name);
  const firstRow = tbl?.sample?.[0] || {};
  const rows = fields.map((field) => {
    const selected = mapping[field] || '';
    const sampleVal = selected && firstRow[selected] !== undefined && firstRow[selected] !== null ? String(firstRow[selected]) : '';
    return `<tr>
      <td><b>${esc(field)}</b></td>
      <td><select class="input" data-change="${actionName}" data-key="${esc(field)}" aria-label="${esc(ariaPrefix)} column for ${esc(field)}">
        ${opt('', selected, 'Not mapped')}
        ${cols.map((c) => opt(c, selected)).join('')}
        ${selected && !cols.includes(selected) ? opt(selected, selected) : ''}
      </select></td>
      <td>${sampleVal ? esc(sampleVal) : '<span class="muted">None</span>'}</td>
    </tr>`;
  }).join('');
  return table(['Canonical field', 'Source column', 'First sample value'], rows, { cls: 'fixed', empty: 'No fields to map.' });
}

function renderKeySelector(label, name, action, columns, selected) {
  return `<label class="field"><span>${label}</span>
    <select class="input" name="${name}" data-change="${action}">
      ${opt('', selected, 'Choose a column')}
      ${columns.map(c => opt(c.name, selected)).join('')}
    </select>
  </label>`;
}

function renderSilverSection(st) {
  const tables = profileTables(st.profile);
  const fields = st.profile.fields;
  const qaTbl = tables.find(t => t.filename === st.qaTable);
  const local = st.metadataSource === currentSourceKey(st);
  const metadataTables = profileTables(st.metadataProfile).filter(t => !local || t.filename !== st.qaTable);
  const metaTbl = metadataTables.find(t => t.filename === st.metaTable);
  const sources = st.sources.map(s => sourceKey(s.name, s.revision));
  const hint = st.metadataError || (!local && !st.metadataBusy && !metadataTables.length
    ? 'This revision has no readable metadata tables.' : '');

  return `<section class="explore-section" id="silver-builder">
    <h2>Build Silver</h2>
    <p class="muted">Map question_text and answer. To add labels, choose a metadata table and a matching column in each table.</p>
    <form class="add-form raw-form" data-submit="ex_build_silver">
      <div class="grid g2">
        <label class="field"><span>QA source</span>
          <select class="input" name="qa_source" data-change="ex_qa_source">
            ${sources.map(key => opt(key, currentSourceKey(st))).join('')}
          </select>
        </label>
        <label class="field"><span>QA table</span>
          <select class="input" name="qa_table" data-change="ex_qa_table">
            ${tables.map(t => opt(t.filename, st.qaTable)).join('')}
          </select>
        </label>
        <label class="field"><span>Metadata source</span>
          <select class="input" name="metadata_source" data-change="ex_meta_source">
            ${sources.map(key => opt(key, st.metadataSource, key === currentSourceKey(st) ? key + ' (same source)' : key)).join('')}
          </select>
        </label>
        <label class="field"><span>Metadata table${local ? ' (optional)' : ''}</span>
          <select class="input" name="metadata_table" data-change="ex_meta_table" ${st.metadataBusy || hint ? 'disabled' : ''}>
            ${opt('', st.metaTable, st.metadataBusy ? 'Loading tables…' : local ? 'None' : 'Select a table')}
            ${metadataTables.map(t => opt(t.filename, st.metaTable)).join('')}
          </select>
        </label>
        ${metaTbl && qaTbl ? renderKeySelector('QA join key', 'qa_key', 'ex_qa_key', qaTbl.columns, st.qaKey)
          + renderKeySelector('Metadata join key', 'metadata_key', 'ex_meta_key', metaTbl.columns, st.metadataKey) : ''}
      </div>
      ${hint ? `<p class="msg" role="alert">${esc(hint)}</p>` : ''}
      ${qaTbl ? card(`QA mapping: ${esc(qaTbl.filename)}`, renderMappingTable(qaTbl, fields, st.qaColumns, 'ex_qa_col', 'QA'), '', false) : ''}
      ${metaTbl ? card(`Metadata mapping: ${esc(metaTbl.filename)}`, renderMappingTable(metaTbl, fields, st.metaColumns, 'ex_meta_col', 'Metadata'), '', false) : ''}
      <div class="row">
        <button type="submit" class="btn primary steady" ${canBuildSilver(st) ? '' : 'disabled'}>Build Silver</button>
      </div>
    </form>
  </section>`;
}

function formatCell(val) {
  if (val === null || val === undefined) return '<span class="muted">null</span>';
  if (typeof val === 'object') return `<code>${esc(JSON.stringify(val))}</code>`;
  return esc(val);
}

function renderSilverResults(st) {
  if (!st.silverRuns.length) return '';
  const active = st.silverRuns.find((r) => r.run_id === st.activeRunId) || st.silverRuns[0];
  const runRows = st.silverRuns.map((r) => `<tr class="${r.run_id === active.run_id ? 'sel' : ''}" data-silver-run="${esc(r.run_id)}">
    <td><button type="button" class="linkbtn" data-act="ex_select_run" data-id="${esc(r.run_id)}"><span title="${esc(r.run_id)}">${esc(compactId(r.run_id))}</span></button></td>
    <td>${esc(r.source)} · ${esc(r.table)}${r.metadata_table ? `<br>${esc(r.metadata_source || r.source)} · ${esc(r.metadata_table)}
      <div class="muted">${esc(r.qa_key)} = ${esc(r.metadata_key)}</div>` : ''}</td>
    <td class="num">${fmt(r.accepted_count ?? 0)}</td>
    <td class="num">${fmt(r.quarantine_count ?? 0)}</td>
    <td>${r.dataset_id ? status('PUBLISHED') : status('READY')}</td>
    <td class="one-line"><button type="button" class="btn sm" data-act="ex_remap_run" data-id="${esc(r.run_id)}">Remap</button></td>
  </tr>`).join('');

  const qSample = active.quarantine_sample || [];
  const qRows = qSample.map((item) => `<tr>
    <td>${formatCell(item.source_row)}</td>
    <td>${esc(item.reason)}</td>
  </tr>`).join('');

  const accSample = active.sample || [];
  const accCols = accSample.length ? Object.keys(accSample[0]) : [];
  const accRows = accSample.map((row) => `<tr>${accCols.map((k) => `<td>${formatCell(row[k])}</td>`).join('')}</tr>`).join('');

  const canCurate = !st.busy && !!st.curateLicense.trim() && st.rightsConfirmed && (active.accepted_count ?? 0) > 0;

  return `<section class="explore-section" id="silver-results">
    <h2>Silver results</h2>
    ${table(['Run', 'Tables', ['Accepted', 'num'], ['Quarantine', 'num'], 'Status', 'Actions'], runRows, { cls: 'raw-table' })}

    <div class="stats three">
      ${statCell(fmt(active.accepted_count ?? 0), 'accepted rows')}
      ${statCell(fmt(active.quarantine_count ?? 0), 'quarantined rows')}
      ${statCell(active.dataset_id ? 'Published' : 'Not published', 'curated dataset')}
    </div>

    ${qSample.length ? card('Quarantine sample', table(['Source row', 'Reason'], qRows, { empty: 'No quarantined rows.' }), `<button type="button" class="btn sm" data-act="ex_remap_run" data-id="${esc(active.run_id)}">Remap &amp; retry</button>`, false) : ''}

    ${accCols.length ? card('Accepted sample', table(accCols.map((c) => esc(c)), accRows, { empty: 'No accepted rows.' }), `<b>${fmt(accSample.length)}</b> shown`, false) : ''}

    ${active.dataset_id ? `<div class="banner info">
      <span>Published ${fmt(active.accepted_count)} pairs under <b>${esc(active.license)}</b>.</span>
      <button type="button" class="btn" data-act="ex_open_dataset" data-id="${esc(active.dataset_id)}" data-count="${active.accepted_count}">Open in Sources</button>
    </div>` : card('Publish Curated English', `<form class="add-form raw-form" data-submit="ex_curate">
      <label class="field"><span>License <span class="req">*</span></span>
        <input class="input" name="curate_license" list="curate-license-list" data-input="ex_curate_license" data-live value="${esc(st.curateLicense)}" placeholder="CC BY 4.0" required>
        <datalist id="curate-license-list">${LICENSE_SUGGESTIONS.map((l) => `<option value="${esc(l)}"></option>`).join('')}</datalist>
      </label>
      <label class="check">
        <input type="checkbox" name="rights_confirmed" data-change="ex_rights" ${st.rightsConfirmed ? 'checked' : ''}>
        I confirm usage rights under this license for ${esc(active.source)}${active.metadata_source && active.metadata_source !== active.source ? ' and ' + esc(active.metadata_source) : ''}.
      </label>
      <div class="row">
        <button type="submit" class="btn primary steady" ${canCurate ? '' : 'disabled'}>Publish curated dataset</button>
      </div>
    </form>`, `Run ${esc(active.run_id)}`, true)}
  </section>`;
}

SCREENS.explore = {
  title: 'Explore Bronze',
  parent: ['sources', 'Sources'],
  mount(page, first) {
    const fromHash = parseExploreHash();
    const st = exploreState();
    const name = fromHash.name || st.name;
    const revision = fromHash.revision || st.revision;
    const changed = st.name !== name || st.revision !== revision;
    if (changed) S.explore = newExploreState(name, revision);
    if (name && revision && (first || changed)) {
      loadExplorerData(name, revision);
    }
  },
  render() {
    const st = exploreState();
    const notice = st.error ? `<p role="alert" class="msg">${esc(st.error)}</p>`
      : st.busy ? `<span role="status" class="small muted">${esc(st.busy)}</span>` : '';
    const title = st.name ? `${esc(st.name)} / ${esc(st.revision)}` : 'Explore Bronze';
    const tables = st.profile?.tables || [];

    return `${head(title, 'Inspect Bronze tables, map columns to Silver, review quarantine and publish Curated English.', `<div class="row">
        <button type="button" class="btn sm" data-act="ex_reload" ${st.busy ? 'disabled' : ''}>Refresh</button>
        <button type="button" class="btn ghost" data-go="sources">Back to Sources</button>
      </div>`)}
      ${notice}
      ${st.profile ? `<div class="stats three">
        ${statCell(fmt(tables.length), 'tables')}
        ${statCell(fmt(st.profile.image_count ?? 0), 'images')}
        ${statCell(fmt(st.silverRuns.length), 'silver results')}
      </div>
      <section class="explore-section" id="table-profiles">
        <h2>Table profiles</h2>
        ${tables.length ? tables.map(renderTableProfile).join('') : '<p class="muted">No tabular files found in this Bronze snapshot.</p>'}
      </section>
      <fieldset class="add-step" ${st.busy ? 'disabled' : ''}>
        ${tables.some(t => !t.error) ? renderSilverSection(st) : ''}
        ${renderSilverResults(st)}
      </fieldset>` : (!st.busy ? '<p class="muted">Select an ingested raw source from Sources to explore.</p>' : '')}`;
  }
};
