// ================= Sample distribution: every source on the dashboard, translated pairs in a batch =================
// The dashboard figures come from `distribution` in GET /datasets: pairs per crop, disease, question type and split.
const SPLITS = [['train', 'Train', '--src-1'], ['validation', 'Val', '--src-2'], ['test', 'Test', '--src-3'], ['held', 'Held', '--faint']];
const EDA_FILTERS = { source: '', crop: '', disease: '', question_type: '' };
const EDA_ORDERS = {
  most: ['Largest first', (a, b) => b.n - a.n], least: ['Smallest first', (a, b) => a.n - b.n],
  name: ['A to Z', (a, b) => className(a).localeCompare(className(b))]
};

function edaState() { return (S.eda ||= { ...EDA_FILTERS, by: 'split', level: 'disease', order: 'most', find: '' }); }
const words = (key) => key.replaceAll('_', ' ');
const sentence = (key) => words(key).replace(/^./, (letter) => letter.toUpperCase());

const sourceSamples = () => pipeline.datasets.flatMap((d) => d.distribution.map((row) => ({ ...row, source: d.dataset_id })));
const matches = (row, filters) => Object.keys(EDA_FILTERS).every((key) => !filters[key] || row[key] === filters[key]);

// One row per class, with its pairs counted once for each way of colouring the bar.
function classStats(samples, sources) {
  return [...Map.groupBy(samples, (row) => JSON.stringify([row.crop, row.disease])).values()].map((rows) => {
    const count = (key, value) => sum(rows.filter((row) => row[key] === value).map((row) => row.pairs));
    return {
      crop: rows[0].crop, disease: rows[0].disease, n: sum(rows.map((row) => row.pairs)),
      split: SPLITS.map(([split]) => count('split', split)), source: sources.map(({ id }) => count('source', id))
    };
  });
}
const batchStats = () => CLASSES.map(({ crop, disease, batch }) => ({ crop, disease, n: sum(batch), outcome: batch })).filter((c) => c.n);
function byCrop(classes, key) {
  return [...new Set(classes.map((c) => c.crop))].map((crop) => {
    const rows = classes.filter((c) => c.crop === crop), add = (k) => rows[0][k].map((_, i) => sum(rows.map((r) => r[k][i])));
    return { crop, n: sum(rows.map((r) => r.n)), [key]: add(key), ...(rows[0].split && { split: add('split') }) };
  });
}
const className = (c) => words(c.disease ? `${c.crop} ${c.disease}` : c.crop);
// Table rows with one crop cell beside its diseases. `order` sorts the crops, then the diseases of each crop.
// `cells` draws the columns after the names, `attrs` adds attributes to the row, `figure` formats the crop total.
const CLASS_HEADS = ['Crop', 'Disease'], BAR_HEAD = ['<span class="sr">Bar</span>', 'grow'];
function classRows(classes, total, cells, { attrs = () => '', figure = fmt, order = EDA_ORDERS.most[1] } = {}) {
  const crops = [...Map.groupBy(classes, (c) => c.crop)].map(([crop, list]) => ({ crop, list, n: sum(list.map(total)) }));
  return crops.sort(order).map(({ crop, list, n }) => list.sort(order).map((c, i) => `<tr ${i ? '' : 'class="first"'} ${attrs(c)}>
    ${i ? '' : `<th scope="row" class="crop" rowspan="${list.length}"><div>${esc(sentence(crop))}<span>${esc(figure(n))}</span></div></th>`}
    ${c.disease ? `<th scope="row">${esc(words(c.disease))}</th>` : ''}${cells(c)}</tr>`).join('')).join('');
}

// Facts computed from the counts: a figure, then what it counts. `has` marks the rows a finding is about.
function imbalance(classes) {
  const bySize = [...classes].sort((a, b) => b.n - a.n), top = bySize[0], low = bySize.at(-1);
  return { id: 'imbalance', value: `${Math.round(top.n / low.n)} to 1`, label: 'ratio of the largest class to the smallest class', has: (c) => c === top || c === low };
}
const classWord = (list) => (list.length === 1 ? 'class' : 'classes');
function batchFindings(classes) {
  const reviewed = (c) => c.n - c.outcome[0], most = [...classes].sort((a, b) => reviewed(b) - reviewed(a))[0], clean = classes.filter((c) => !reviewed(c));
  return [
    imbalance(classes),
    { id: 'review', value: `${reviewed(most)} / ${most.n}`, label: `pairs sent to review in ${className(most)}`, has: (c) => c === most },
    clean.length && { id: 'clean', value: clean.length, label: `${classWord(clean)} with no review`, has: (c) => clean.includes(c) }
  ].filter(Boolean);
}
// How many diseases have a sample in each split. `has` marks the diseases that the split does not have.
function sourceFindings(classes) {
  const known = classes.filter((c) => c.disease !== 'unknown');
  return known.length ? SPLITS.filter(([split]) => split !== 'held').map(([id, label, colour], i) => {
    const missing = known.filter((c) => !c.split[i]);
    return { id, label, colour, missing: missing.length, total: known.length, has: (c) => missing.includes(c) };
  }) : [];
}
// On the dashboard, a click on a split marks the missing diseases in the table.
function renderCoverage(findings, canMark) {
  const rows = findings.map(({ id, label, colour, missing, total }) => {
    const body = `<span class="ln"><span>${label}</span><b>${fmt(total - missing)} / ${fmt(total)}</b></span>
      <span class="meter"><span style="width:${100 * (total - missing) / total}%;background:var(${colour})"></span></span>`;
    const title = `${label} has no sample of ${fmt(missing)} ${missing === 1 ? 'disease' : 'diseases'}`;
    return canMark ? `<button class="share-row" data-act="eda_find" data-id="${id}" aria-pressed="${id === edaState().find}" title="${title}">${body}</button>` : `<div class="share-row" title="${title}">${body}</div>`;
  }).join('');
  return rows ? `<section class="share"><h3>Diseases in each split</h3>${rows}</section>` : '';
}

ACTIONS.eda_set = (el) => {
  const { key } = el.dataset;
  Object.assign(edaState(), { [key]: el.value, find: '', ...(key === 'crop' && { disease: '' }) });
};
ACTIONS.eda_clear = () => { Object.assign(edaState(), EDA_FILTERS, { find: '' }); };
ACTIONS.eda_find = (el) => { const st = edaState(); st.find = st.find === el.dataset.id ? '' : el.dataset.id; };

// `limit` keeps the largest parts and counts the rest in one line.
function shareBars(title, parts, limit = Infinity) {
  const total = sum(parts.map((p) => p[1])), shown = parts.filter((p) => p[1]).sort((a, b) => b[1] - a[1]);
  return `<section class="share"><h3>${title}</h3>${shown.slice(0, limit).map(([label, n]) => `<div class="share-row" title="${fmt(n)} samples"><span class="ln"><span>${esc(label)}</span><b>${pct(n, total, 0)}</b></span>
    <span class="meter"><span style="width:${100 * n / total}%"></span></span></div>`).join('')}${shown.length > limit ? `<p class="hint">${fmt(shown.length - limit)} more, ${pct(sum(shown.slice(limit).map((p) => p[1])), total, 0)} of the samples</p>` : ''}</section>`;
}
function edaSelect(key, label, options) {
  return `<label class="field">${label}<select class="input" ${EDA_FILTERS[key] === '' && edaState()[key] ? 'data-on' : ''} data-change="eda_set" data-key="${key}">${options.map(([v, text]) => opt(v, edaState()[key], text)).join('')}</select></label>`;
}
// The samples of a view: its classes, the parts of each bar, the extra columns, and the panels at the side.
function sourceView() {
  const st = edaState(), sources = summarizeSources(), samples = sourceSamples();
  const classes = classStats(samples.filter((row) => matches(row, st)), sources);
  const pick = (key, label, all, rows = samples) => edaSelect(key, label, [['', all], ...[...new Set(rows.map((row) => row[key]))].sort().map((v) => [v, sentence(v)])]);
  const questions = Map.groupBy(samples.filter((row) => matches(row, st)), (row) => row.question_type);
  const parts = {
    split: SPLITS.map(([, label, colour], i) => [label, colour, i]),
    source: sources.map(({ id, colour }, i) => [sourceName(id), colour, i])
  };
  return {
    classes, by: st.by, unit: 'samples', whole: sum(samples.map((row) => row.pairs)), findings: sourceFindings(classes), parts: parts[st.by],
    columns: SPLITS.map(([split, label], i) => [label, (r) => r.split[i], split]).filter(([, , split]) => split !== 'held' || samples.some((row) => row.split === 'held')),
    questions: [...questions].map(([label, rows]) => [label, sum(rows.map((row) => row.pairs))]),
    filters: `${sources.length > 1 ? edaSelect('source', 'Source', [['', 'All sources'], ...sources.map(({ id }) => [id, sourceName(id)])]) : ''}
      ${pick('crop', 'Crop', 'All crops')}${pick('disease', 'Disease', 'All diseases', samples.filter((row) => !st.crop || row.crop === st.crop))}
      ${pick('question_type', 'Question type', 'All types')}`,
    colours: sources.length > 1 ? edaSelect('by', 'Colour', [['split', 'Split'], ['source', 'Source']]) : ''
  };
}
function batchView() {
  const classes = batchStats();
  return {
    classes, by: 'outcome', unit: 'pairs', whole: sum(classes.map((c) => c.n)), findings: classes.length ? batchFindings(classes) : [],
    parts: OUTCOMES.map(([label, colour], i) => [label, colour, i]), columns: [['To review', (r) => r.n - r.outcome[0]]],
    questions: QUESTION_TYPES.map(([label, n]) => [label, n]), filters: '', colours: ''
  };
}
function renderFindings(findings) {
  const { find } = edaState();
  return findings.length ? `<section><h3>Check these</h3>${findings.map((f) => `<button class="find-i" data-act="eda_find" data-id="${f.id}" aria-pressed="${f.id === find}"><b>${f.value}</b><span>${esc(f.label)}</span></button>`).join('')}</section>` : '';
}
function edaSide({ by, findings, questions }) {
  return `${by === 'outcome' ? renderFindings(findings) : renderCoverage(findings, true)}
    ${shareBars('Question type', questions)}`;
}
// The batch report keeps the facts beside the table. The dashboard shows them in its right pane.
function edaSection(isBatch) {
  const st = edaState(), view = isBatch ? batchView() : sourceView(), { classes, by, whole, unit } = view;
  if (!whole) return `<section class="eda"><h2>Sample distribution</h2>${noData(`No ${unit} yet`)}</section>`;
  const total = sum(classes.map((c) => c.n)), rows = st.level === 'crop' ? byCrop(classes, by) : classes, max = Math.max(...rows.map((r) => r.n));
  const marked = view.findings.find((f) => f.id === st.find);
  // A crop row is marked when one of its classes is.
  const isMarked = (r) => (r.disease ? marked.has(r) : classes.some((c) => c.crop === r.crop && marked.has(c)));
  const title = (r) => `${sentence(className(r))}, ${pct(r.n, total)} of these ${unit}: ${view.parts.filter(([, , i]) => r[by][i]).map(([label, , i]) => `${label} ${fmt(r[by][i])}`).join(', ')}`;
  const body = classRows(rows, (r) => r.n, (r) => `<td><span class="dist-bar" style="width:${(r.n / max) * 100}%">${view.parts.map(([, colour, i]) => (r[by][i] ? `<i style="flex:${r[by][i]};background:var(${colour})"></i>` : '')).join('')}</span></td>
    <td class="num"><b>${fmt(r.n)}</b></td>${view.columns.map(([, count]) => `<td class="num muted">${count(r) ? fmt(count(r)) : ''}</td>`).join('')}`,
    { attrs: (r) => `${marked ? `data-on="${isMarked(r)}"` : ''} title="${esc(title(r))}"`, figure: (n) => (n / total < .005 ? '<1%' : pct(n, total, 0)), order: EDA_ORDERS[st.order][1] });
  const legend = view.parts.map(([label, colour, i]) => [label, sum(rows.map((r) => r[by][i])), colour]).filter(([, n]) => n);
  const filtered = !isBatch && Object.keys(EDA_FILTERS).some((key) => st[key]);
  return `<section class="eda">
    <div class="head"><div><h2>Sample distribution</h2><p class="sub"><b>${fmt(total)}</b> ${filtered ? `of ${fmt(whole)} ${unit}, <b>${pct(total, whole)}</b> of the total` : unit}</p></div>
      ${filtered ? '<button class="btn sm" data-act="eda_clear">Clear filters</button>' : ''}</div>
    <div class="eda-tools">${view.filters}${edaSelect('level', 'Rows', [['disease', 'By disease'], ['crop', 'By crop']])}${view.colours}${edaSelect('order', 'Order', Object.entries(EDA_ORDERS).map(([key, [label]]) => [key, label]))}</div>
    <div ${isBatch ? 'class="eda-cols"' : ''}>
      <div>
        ${ratio(legend.map(([label, n, colour]) => [`${label} (${pct(n, total, 0)})`, n, colour]))}
        ${table([...(st.level === 'crop' ? ['Crop'] : CLASS_HEADS), BAR_HEAD, [isBatch ? 'Pairs' : 'Samples', 'num'], ...view.columns.map(([label]) => [label, 'num'])], body, { cls: 'dist' })}
      </div>
      ${isBatch ? `<div class="eda-side">${edaSide(view)}</div>` : ''}
    </div></section>`;
}
