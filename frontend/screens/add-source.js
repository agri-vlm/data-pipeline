// ================= Add source: source, data, schema, ingest =================
// Follows docs/architecture/ingestion.md: the adapter maps each input row to one image record, labels go through the
// glossary before ingestion, and an image with an unclear license is held. Every figure is counted from SAMPLE_FILE.
const RECORD_FIELDS = [
  { key: 'source_ref', required: true, names: ['file', 'filename', 'image'] },
  { key: 'crop', required: true, names: ['crop', 'plant'] },
  { key: 'disease', required: true, names: ['disease', 'condition', 'label'] },
  { key: 'question', required: true, names: ['question'] },
  { key: 'answer', required: true, names: ['answer'] },
  { key: 'capture_setting', names: ['capture_setting', 'place'] },
  { key: 'group_key', names: ['leaf_id', 'leaf_no'] },
  { key: 'acquisition', names: ['acquisition'] }
];
const ADD_STEPS = ['Source', 'Data', 'Schema', 'Ingest'];
const LICENSES = ['CC BY 4.0', 'CC BY-SA 4.0', 'CC BY-NC 4.0', 'Not clear'];
const COLUMNS = Object.keys(SAMPLE_FILE[0]).filter((c) => c !== 'hash');   // the pipeline computes `hash` from the image bytes
const SCHEMA_CLASSES = Object.entries(LABEL_SCHEMA.fields.find((f) => f.key === 'disease').optionsBy).flatMap(([crop, list]) => list.map((d) => `${crop}.${d}`));
const CAPTURES = LABEL_SCHEMA.fields.find((f) => f.key === 'capture_setting').options;

const newDraft = () => ({ step: 0, name: '', from: 'upload', files: [], url: '', license: '', read: false, queued: false, column: 'condition',
  fields: Object.fromEntries(RECORD_FIELDS.map((f) => [f.key, COLUMNS.find((c) => f.names.includes(c)) || ''])), classes: {}, captures: {} });
function addState() { return (S.add ||= { draft: newDraft(), queued: [] }); }
const draft = () => addState().draft;

// ---------- where the data comes from ----------
// A person gives files or a link; where the server keeps the data is not their concern.
const ORIGINS = [['upload', 'Upload', 'upload-simple'], ['url', 'URL', 'link']];
const TABLE_FILE = /\.(csv|jsonl|parquet|zip)$/i;
// The dataset of a Hugging Face page, or null for any other link.
const hfDataset = (url) => url.match(/^https:\/\/huggingface\.co\/datasets\/([\w.-]+\/[\w.-]+)\/?$/)?.[1];
function urlError(url) {
  if (!URL.canParse(url) || new URL(url).protocol !== 'https:') return 'Use a link that starts with https://';
  return hfDataset(url) || TABLE_FILE.test(new URL(url).pathname) ? '' : 'Use a Hugging Face dataset page, or a link to a CSV, JSONL, Parquet or ZIP file.';
}
const filesError = (files) => (files.some((f) => TABLE_FILE.test(f.name)) ? '' : 'Add a CSV, JSONL, Parquet or ZIP file.');
const originError = (d) => (d.from === 'url' ? urlError(d.url.trim()) : filesError(d.files));
const originText = (d) => (d.from === 'url' ? d.url.trim() : d.files.map((f) => f.name).join(', '));
const fileSize = (bytes) => (bytes < 1e6 ? `${fmt(Math.ceil(bytes / 1e3))} KB` : bytes < 1e9 ? `${(bytes / 1e6).toFixed(1)} MB` : `${(bytes / 1e9).toFixed(1)} GB`);

// ---------- counting ----------
const norm = (text) => text.trim().toLowerCase().replace(/\W+/g, '_');
const nameError = (d) => (!/^\w+$/.test(d.name) ? 'Use letters, numbers and underscores.' : [...SOURCES, ...addState().queued].some((s) => s !== d && s.name === d.name) ? 'This name is in use.' : '');
function countBy(items, key) {
  const n = new Map();
  items.forEach((x) => n.set(key(x), (n.get(key(x)) || 0) + 1));
  return [...n].sort((a, b) => b[1] - a[1]);
}
// The schema class for a raw crop and disease, or '' when a reviewer must select it.
function matchClass(crop, disease) {
  const c = norm(crop), d = norm(disease) || 'unknown';
  const term = GLOSSARY.find((g) => g.key.startsWith(`${c}.`) && [g.en, g.alias].some((t) => t && norm(t) === d));
  return term?.key || (SCHEMA_CLASSES.includes(`${c}.${d}`) ? `${c}.${d}` : '');
}
const matchCapture = (raw) => (!raw ? 'unknown' : CAPTURES.includes(norm(raw)) ? norm(raw) : '');

// Applies the mapping of a draft to the file.
function mapFile(d) {
  const cell = (row, key) => (d.fields[key] ? row[d.fields[key]] : '');
  const images = [...new Map(SAMPLE_FILE.map((r) => [r.file, r])).values()], unique = [...new Map(images.map((r) => [r.hash, r])).values()];
  const rawClass = (r) => [cell(r, 'crop'), cell(r, 'disease')].map((v) => v || '(empty)').join(', ');
  const classOf = (r) => d.classes[rawClass(r)] ?? matchClass(cell(r, 'crop'), cell(r, 'disease'));
  const captureOf = (r) => d.captures[cell(r, 'capture_setting')] ?? matchCapture(cell(r, 'capture_setting'));
  // Values with no automatic match come first, and stay there after the reviewer selects one.
  const values = (raw, value, auto) => countBy(images, raw).map(([text, n]) => { const r = images.find((x) => raw(x) === text); return { raw: text, n, value: value(r), auto: auto(r) }; }).sort((a, b) => !!a.auto - !!b.auto);
  const classes = values(rawClass, classOf, (r) => matchClass(cell(r, 'crop'), cell(r, 'disease'))), captures = d.fields.capture_setting ? values((r) => cell(r, 'capture_setting'), captureOf, (r) => matchCapture(cell(r, 'capture_setting'))) : [];
  const missing = RECORD_FIELDS.filter((f) => f.required && !d.fields[f.key]), open = [...classes, ...captures].filter((v) => !v.value);
  const unknown = unique.filter((r) => classOf(r).endsWith('.unknown')).length;
  return { cell, classOf, captureOf, images, unique, classes, captures, missing, open, unknown,
    pairs: SAMPLE_FILE.filter((r) => cell(r, 'question') && cell(r, 'answer')).length, ready: !missing.length && !open.length };
}

// ---------- actions ----------
ACTIONS.as_new = () => { if (draft().queued) addState().draft = newDraft(); go('addsource'); };
ACTIONS.as_open = (el) => { addState().draft = addState().queued.find((d) => d.name === el.dataset.id); go('addsource'); };
ACTIONS.as_text = (el) => { draft()[el.dataset.key] = el.value; };
// New data must be read again before the next steps open.
ACTIONS.as_from = (el) => { Object.assign(draft(), { from: el.dataset.id, read: false }); };
ACTIONS.as_url = (el) => { Object.assign(draft(), { url: el.value, read: false }); };
// Closing the file dialog with no selection keeps the files already there.
ACTIONS.as_files = (el) => { if (el.files.length) Object.assign(draft(), { files: [...el.files], read: false }); };
ACTIONS.as_read = () => { const d = draft(); if (!nameError(d) && !originError(d) && d.license) Object.assign(d, { read: true, step: 1 }); };
ACTIONS.as_step = (el) => { draft().step = +el.dataset.id; };
ACTIONS.as_column = (el) => { draft().column = el.dataset.id; };
// A new column brings new raw values, so the choices made for the old column do not apply.
ACTIONS.as_field = (el) => {
  const d = draft(), { key } = el.dataset;
  d.fields[key] = el.value;
  if (key === 'crop' || key === 'disease') d.classes = {};
  if (key === 'capture_setting') d.captures = {};
};
ACTIONS.as_value = (el) => { draft()[el.dataset.kind][el.dataset.key] = el.value; };
ACTIONS.as_start = () => {
  const d = draft(), st = addState(), m = mapFile(d);
  // A disease that the schema does not have goes to the glossary as a new term.
  const terms = m.classes.filter((c) => c.value.endsWith('.unknown') && !c.raw.endsWith('(empty)')).map((c) => ({ term: c.raw.split(', ')[1].toLowerCase(), n: c.n, src: d.name }));
  d.queued = true;
  st.queued.push(d);
  UNSEEN.push(...terms);
  change({ did: 'added', on: d.name, from: '', to: 'Queued', why: `${fmt(m.unique.length)} images, ${fmt(m.pairs)} pairs` }, `${d.name} is in the queue`, () => {
    if (d.run) { toast(`${d.run.id} uses ${d.name}`); return; }
    d.queued = false;
    st.queued.splice(st.queued.indexOf(d), 1);
    st.draft = d;
    terms.forEach((t) => { if (UNSEEN.includes(t)) UNSEEN.splice(UNSEEN.indexOf(t), 1); });
  });
  go('sources');
};

// ---------- steps ----------
const statCell = (value, label) => `<div class="stat"><b>${value}</b><span>${label}</span></div>`;
// The file input covers the whole area, so the browser handles click, keyboard and drop.
function uploadArea(d) {
  const total = sum(d.files.map((f) => f.size)), shown = d.files.slice(0, 2).map((f) => f.name).join(', ');
  return `<label class="drop"><input type="file" multiple accept=".csv,.jsonl,.parquet,.zip,image/*" data-change="as_files" aria-label="Files to upload">
    <i class="ph ph-upload-simple"></i>${d.files.length ? `<span class="drop-name"><b>${esc(shown)}</b>${d.files.length > 2 ? ` and ${d.files.length - 2} more` : ''}</span><span class="hint">${fileSize(total)}. Select again to replace.</span>`
    : '<b>Select files or drop them here</b><span class="hint">CSV, JSONL, Parquet or ZIP, with the images</span>'}</label>
    <span class="msg" role="alert">${d.files.length ? filesError(d.files) : ''}</span>`;
}
function urlArea(d) {
  const url = d.url.trim(), err = url && urlError(url), hf = hfDataset(url);
  return `<input class="input" inputmode="url" data-input="as_url" data-live value="${esc(d.url)}" placeholder="https://huggingface.co/datasets/owner/name" aria-label="URL" aria-invalid="${!!err}">
    ${err ? `<span class="msg" role="alert">${err}</span>` : `<span class="hint">${hf ? `Hugging Face dataset <b>${esc(hf)}</b>` : url ? 'Link to a file' : 'A Hugging Face dataset page, or a link to a file'}</span>`}`;
}
function fileStep(d) {
  const err = d.name && nameError(d);
  const field = (label, control, hint) => `<label class="field">${label}${control}${hint}</label>`;
  return `<form class="add-form" data-submit="as_read">
    ${field('Name', `<input class="input" data-input="as_text" data-live data-key="name" value="${esc(d.name)}" placeholder="WildLeafVQA" aria-invalid="${!!err}">`, `<span class="msg" role="alert">${err || ''}</span>`)}
    <div class="field origin" role="group" aria-label="Data">Data<div class="chips">${ORIGINS.map(([id, label, icon]) => `<button type="button" class="chip" data-act="as_from" data-id="${id}" aria-pressed="${d.from === id}"><i class="ph ph-${icon}"></i>${label}</button>`).join('')}</div>
      ${d.from === 'url' ? urlArea(d) : uploadArea(d)}</div>
    ${field('License', `<select class="input" data-change="as_text" data-key="license">${opt('', d.license, 'Select a license')}${LICENSES.map((l) => opt(l, d.license)).join('')}</select>`, '<span class="hint">If the license is not clear, all images are held.</span>')}
    <div><button class="btn primary steady" ${nameError(d) || originError(d) || !d.license ? 'disabled' : ''}>Read data</button></div></form>`;
}
function dataStep(d) {
  const rows = SAMPLE_FILE, m = mapFile(d), values = countBy(rows, (r) => r[d.column]);
  const column = (c) => {
    const filled = rows.filter((r) => r[c]).length;
    return `<tr data-act="as_column" data-id="${c}" class="${c === d.column ? 'sel' : ''}"><td><button type="button" class="linkbtn" data-act="as_column" data-id="${c}" aria-pressed="${c === d.column}">${c}</button></td>
      <td>${progress(filled, rows.length, 'filled', filled < rows.length ? '--s-pending' : '--s-pass')}</td><td class="num"><b>${fmt(new Set(rows.map((r) => r[c]).filter(Boolean)).size)}</b></td><td>${esc(rows.find((r) => r[c])[c])}</td></tr>`;
  };
  const top = values.slice(0, 12);
  return `<p class="sub">Sample rows. This demo does not read your ${d.from === 'url' ? 'link' : 'files'}.</p>
    <div class="stats">${statCell(fmt(rows.length), 'rows')}${statCell(fmt(m.images.length), 'images')}${statCell(fmt(rows.length - m.pairs), 'rows with no question or answer')}${statCell(fmt(m.images.length - m.unique.length), 'duplicate images')}</div>
    <div class="cols"><div class="wide">${card('Columns', table(['Column', 'Rows', ['Different values', 'num'], 'Example'], COLUMNS.map(column).join(''), { cls: 'fixed' }), '', false)}</div>
      <div class="narrow">${card(`Values in ${esc(d.column)}`, `<div class="vals">${top.map(([v, n]) => `<div><span class="ln"><span>${esc(v || '(empty)')}</span><b>${fmt(n)}</b></span><span class="dist-bar" style="width:${(n / top[0][1]) * 100}%"><i style="flex:1;background:var(${v ? '--blue' : '--s-pending'})"></i></span></div>`).join('')}</div>
        <p class="sub small">${top.length} of ${fmt(values.length)} values</p>`)}</div></div>`;
}
function schemaStep(d) {
  const m = mapFile(d), row = SAMPLE_FILE[0];
  const result = { crop: () => m.classOf(row).split('.')[0], disease: () => m.classOf(row).split('.')[1], capture_setting: () => m.captureOf(row) };
  const mapped = RECORD_FIELDS.map((f) => {
    const raw = m.cell(row, f.key), value = result[f.key] ? result[f.key]() : raw;
    return `<tr><td>${f.key}${f.required ? ' <span class="req">*</span>' : ''}</td><td><select class="input" data-change="as_field" data-key="${f.key}" aria-label="Column for ${f.key}">${opt('', d.fields[f.key], 'No column')}${COLUMNS.map((c) => opt(c, d.fields[f.key])).join('')}</select></td>
      <td>${esc(raw) || '<span class="muted">–</span>'}</td><td>${value ? `<b>${esc(value)}</b>` : '<span class="muted">–</span>'}</td></tr>`;
  }).join('');
  const set = [['license', d.license], ['group_method', d.fields.group_key ? 'metadata' : 'none'], ['content_hash', row.hash]]
    .map(([k, v]) => `<tr><td>${k}</td><td class="muted">Set by the pipeline</td><td><span class="muted">–</span></td><td><b>${esc(v)}</b></td></tr>`).join('');
  const valueTable = (title, kind, values, options) => card(title, table(['In the file', ['Images', 'num'], 'In the schema', 'State'], values.map((v) => `<tr><td>${esc(v.raw)}</td><td class="num"><b>${fmt(v.n)}</b></td>
    <td><select class="input" data-change="as_value" data-kind="${kind}" data-key="${esc(v.raw)}" aria-label="Schema value for ${esc(v.raw)}">${opt('', v.value, 'Select a value')}${options.map((o) => opt(o, v.value)).join('')}</select></td>
    <td>${status(!v.value ? 'NEEDS REVIEW' : v.value.endsWith('unknown') ? 'UNKNOWN' : 'OK')}</td></tr>`).join(''), { cls: 'fixed map', empty: 'No column selected' }), `<b>${values.filter((v) => v.value).length} / ${values.length}</b>`, false);
  return `${card('Fields', table(['Record field', 'Column in the file', 'First row', 'In the record'], mapped + set, { cls: 'fixed' }), `<b>${RECORD_FIELDS.filter((f) => f.required && d.fields[f.key]).length} / ${RECORD_FIELDS.filter((f) => f.required).length}</b> required`, false)}
    ${valueTable('Classes', 'classes', m.classes, SCHEMA_CLASSES)}
    ${valueTable('Capture setting', 'captures', m.captures, CAPTURES)}`;
}
function ingestStep(d) {
  const m = mapFile(d), held = d.license === 'Not clear', known = m.unique.length - m.unknown;
  const state = d.queued ? 'QUEUED' : !m.ready ? 'NEEDS REVIEW' : held ? 'HELD' : 'READY';
  const now = new Map(classStats('').map((c) => [`${c.crop}.${c.disease}`, c.n]));
  const added = countBy(m.unique.filter((r) => m.classOf(r)), m.classOf).map(([key, n]) => ({ crop: key.split('.')[0], disease: key.split('.')[1], n, before: now.get(key) || 0 })), max = Math.max(...added.map((a) => a.before + a.n));
  const parts = held ? [['held', m.unique.length, '--s-pending']] : [['with a known class', known, '--s-pass'], ['with an unknown class', m.unknown, '--s-pending']];
  const all = m.classes.length + m.captures.length, required = RECORD_FIELDS.filter((f) => f.required).length;
  const checks = [['Required fields', !m.missing.length, `${required - m.missing.length} / ${required} have a column`], ['Schema values', !m.open.length, `${all - m.open.length} / ${all} selected`], ['License', !held, esc(d.license)]];
  const config = [`${d.name}:`, d.from === 'url' ? `  url: ${d.url.trim()}` : `  upload: [${originText(d)}]`, `  license: ${d.license}`, `  schema: ${LABEL_SCHEMA.version}`, `  glossary: ${LABEL_SCHEMA.glossary.split(' ')[1]}`, '  fields:', ...RECORD_FIELDS.filter((f) => d.fields[f.key]).map((f) => `    ${f.key}: ${d.fields[f.key]}`),
    '  classes:', ...m.classes.map((c) => `    "${c.raw}": ${c.value || '?'}`), ...(m.captures.length ? ['  capture_setting:', ...m.captures.map((c) => `    "${c.raw}": ${c.value || '?'}`)] : [])].join('\n');
  return `${hero(status(state), m.missing.length || m.open.length ? progress(all - m.open.length, all, 'schema values selected', '--s-pending') : ratio(parts), held ? 'The images stay out of all splits until the license is clear.' : '')}
    <div class="stats three">${statCell(fmt(m.pairs), 'pairs to add')}${statCell(fmt(SAMPLE_FILE.length - m.pairs), 'empty rows to remove')}${statCell(fmt(m.images.length - m.unique.length), 'duplicate images to merge')}</div>
    <div class="cols"><div class="wide">${card('Images for each class', table([...CLASS_HEADS, BAR_HEAD, ['Now', 'num'], ['New', 'num'], ['Total', 'num']], classRows(added, (a) => a.n, (a) => `<td><span class="dist-bar" style="width:${((a.before + a.n) / max) * 100}%"><i style="flex:${a.before};background:var(--line-2)"></i><i style="flex:${a.n};min-width:3px;background:var(--blue)"></i></span></td>
        <td class="num muted">${fmt(a.before)}</td><td class="num"><b>+${fmt(a.n)}</b></td><td class="num">${fmt(a.before + a.n)}</td>`, { figure: (n) => `+${fmt(n)}` }), { cls: 'dist', empty: 'No classes selected' }), '', false)}</div>
      <div class="narrow">${card('Checks', table(['Check', 'State'], checks.map(([name, ok, text]) => `<tr><td>${name}<div class="small muted">${text}</div></td><td>${status(ok ? 'PASS' : 'NEEDS REVIEW')}</td></tr>`).join('')), '', false)}</div></div>
    <details class="why"><summary>Adapter config</summary><pre class="call">${esc(config)}</pre></details>
    ${endpointList([['POST', `${API}/ingestion/uploads`, 'Send files from the browser and get an upload_id'], ['POST', `${API}/ingestion/sources/profile`, 'Read an upload_id or a URL, save its revision, and count columns and values'], ['PUT', `${API}/ingestion/sources/{name}`, 'Save the adapter config'], ['POST', `${API}/ingestion/runs`, 'Start Image Verification for the sources in the queue']])}`;
}

SCREENS.addsource = {
  title: 'Add source',
  parent: ['sources', 'Sources'],
  render() {
    const d = draft(), last = ADD_STEPS.length - 1;
    const next = d.step === last ? `<button class="btn primary steady" data-act="as_start" ${!d.queued && mapFile(d).ready ? '' : 'disabled'}>Add to queue</button>`
      : `<button class="btn primary steady" data-act="as_step" data-id="${d.step + 1}" ${d.read ? '' : 'disabled'}>Next</button>`;
    return `${head(d.read ? esc(d.name) : 'Add source', d.read ? esc(originText(d)) : '', `<div class="row"><button class="btn steady" data-act="as_step" data-id="${d.step - 1}" ${d.step ? '' : 'disabled'}>Back</button>${next}</div>`)}
      <div class="chips" role="group" aria-label="Steps">${ADD_STEPS.map((s, i) => `<button class="chip" data-act="as_step" data-id="${i}" aria-pressed="${i === d.step}" ${i && !d.read ? 'disabled' : ''}><span class="n">${i + 1}</span>${s}</button>`).join('')}</div>
      <fieldset class="add-step" ${d.queued && d.step !== 1 ? 'disabled' : ''}>${[fileStep, dataStep, schemaStep, ingestStep][d.step](d)}</fieldset>`;
  }
};
