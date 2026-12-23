// ================= Class distribution: source images on the dashboard, translated pairs in a batch =================
// Every figure is derived from CLASSES and QUESTION_TYPES in data.js, so the panels cannot disagree.
const CLASS_FLOOR = 200;   // Phase 1 keeps at least this many images per class (docs/architecture/ingestion.md)
const COLOUR_BY = { split: ['TRAIN', 'VAL', 'TEST'], source: SOURCES.map((s) => s.name), capture: ['Field', 'Lab'] };
const SERIES = ['--blue', '--teal', '--pink'];
const OUTCOME_SERIES = OUTCOMES.map((o) => o[1]);

function edaState() { return (S.eda ||= { source: '', by: 'split', level: 'disease', find: '' }); }
const words = (key) => key.replaceAll('_', ' ');

// One row per class of the source images, with the counts for every way of colouring it.
// The 70/10/20 split is worked out per source here; the real counts come from the split ledger.
function classStats(source) {
  return CLASSES.map(({ crop, disease, field, lab, expert }) => {
    const kept = [[field, 0], [0, lab], expert].map((pair, i) => (!source || SOURCES[i].name === source ? pair : [0, 0])), bySource = kept.map(sum);
    const n = sum(bySource), val = sum(bySource.map((x) => Math.round(x * 0.1))), test = sum(bySource.map((x) => Math.round(x * 0.2)));
    return { crop, disease, n, split: [n - val - test, val, test], source: bySource, capture: [0, 1].map((k) => sum(kept.map((p) => p[k]))) };
  }).filter((c) => c.n);
}
const batchStats = () => CLASSES.map(({ crop, disease, batch }) => ({ crop, disease, n: sum(batch), outcome: batch })).filter((c) => c.n);
function byCrop(classes, key) {
  return [...new Set(classes.map((c) => c.crop))].map((crop) => {
    const rows = classes.filter((c) => c.crop === crop), add = (k) => rows[0][k].map((_, i) => sum(rows.map((r) => r[k][i])));
    return { crop, n: sum(rows.map((r) => r.n)), [key]: add(key), ...(rows[0].split && { split: add('split') }) };
  });
}
const className = (c) => `${words(c.crop)}${c.disease ? `, ${words(c.disease)}` : ''}`;

// Facts computed from the counts: a figure, then what it counts. `has` marks the rows a finding is about.
function imbalance(classes) {
  const bySize = [...classes].sort((a, b) => b.n - a.n), top = bySize[0], low = bySize.at(-1);
  return { id: 'imbalance', value: `${Math.round(top.n / low.n)}×`, label: 'largest class to smallest class', has: (c) => c === top || c === low };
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
function sourceFindings(classes) {
  const known = classes.filter((c) => c.disease !== 'unknown'), few = known.filter((c) => c.n < CLASS_FLOOR), lab = known.filter((c) => !c.capture[0]);
  const unknown = sum(classes.filter((c) => c.disease === 'unknown').map((c) => c.n));
  return [
    known.length && imbalance(known),
    few.length && { id: 'few', value: few.length, label: `${classWord(few)} below ${CLASS_FLOOR} images`, has: (c) => few.includes(c) },
    lab.length && { id: 'lab', value: lab.length, label: `${classWord(lab)} with no field image`, has: (c) => lab.includes(c) },
    unknown && { id: 'unknown', value: fmt(unknown), label: 'images with no disease label', has: (c) => c.disease === 'unknown' }
  ].filter(Boolean);
}

ACTIONS.eda_set = (el) => { Object.assign(edaState(), { [el.dataset.key]: el.value, find: '' }); };
ACTIONS.eda_find = (el) => { const st = edaState(); st.find = st.find === el.dataset.id ? '' : el.dataset.id; };

function shareBar(title, parts) {
  const total = sum(parts.map((p) => p[1]));
  return `<section class="share"><h3>${title}</h3>
    <span class="bar thin" aria-hidden="true">${parts.map(([, n], i) => (n ? `<span style="flex:${n};background:var(${SERIES[i]})"></span>` : '')).join('')}</span>
    ${parts.map(([label, n], i) => `<span class="ln"><span><i class="sw" style="background:var(${SERIES[i]})"></i>${label}</span><span>${fmt(n)}</span><b>${pct(n, total, 0)}</b></span>`).join('')}</section>`;
}
function edaSection(isBatch) {
  const st = edaState(), source = isBatch ? '' : st.source, classes = isBatch ? batchStats() : classStats(source);
  const by = isBatch ? 'outcome' : st.by, total = sum(classes.map((c) => c.n));
  const parts = isBatch ? OUTCOMES.map((o) => o[0]) : COLOUR_BY[by], colours = isBatch ? OUTCOME_SERIES : SERIES;
  const rows = (st.level === 'crop' ? byCrop(classes, by) : classes).sort((a, b) => b.n - a.n), max = rows[0]?.n;
  const last = isBatch ? ['To review', (r) => r.n - r.outcome[0]] : ['TEST', (r) => r.split[2]];
  const found = isBatch ? batchFindings(classes) : sourceFindings(classes), marked = found.find((f) => f.id === st.find);
  // A crop row is marked when one of its classes is.
  const isMarked = (r) => (r.disease ? marked.has(r) : classes.some((c) => c.crop === r.crop && marked.has(c)));
  const pick = (key, label, options) => `<label class="field">${label}<select class="input" data-change="eda_set" data-key="${key}">${options.map(([v, text]) => opt(v, st[key], text)).join('')}</select></label>`;
  const having = (disease) => sum(classes.filter((c) => c.disease === disease).map((c) => c.n)), healthy = having('healthy'), unknown = having('unknown');
  const questions = QUESTION_TYPES.map(([label, batch, ...n]) => [label, isBatch ? batch : sum(n.filter((_, i) => !source || SOURCES[i].name === source))]);
  const title = (r) => `${className(r)}: ${parts.map((p, i) => `${p} ${fmt(r[by][i])}`).join(', ')}`;
  const body = rows.map((r) => `<tr ${marked ? `data-on="${isMarked(r)}"` : ''} title="${esc(title(r))}"><th scope="row">${esc(className(r))}</th>
    <td><span class="dist-bar" style="width:${(r.n / max) * 100}%">${r[by].map((n, i) => (n ? `<i style="flex:${n};background:var(${colours[i]})"></i>` : '')).join('')}</span></td>
    <td class="num"><b>${fmt(r.n)}</b></td><td class="num muted">${pct(r.n, total)}</td><td class="num">${fmt(last[1](r))}</td></tr>`).join('');
  return `<section class="eda">
    <div class="head"><div><h2>Class distribution</h2><p class="sub">${figures(fmt(total))} ${isBatch ? 'pairs' : 'source images'}</p></div>
      <div class="row">${isBatch ? '' : pick('source', 'Source', [['', 'All sources'], ...SOURCES.map((s) => [s.name, s.name])])}${pick('level', 'Rows', [['disease', 'Crop and disease'], ['crop', 'Crop']])}${isBatch ? '' : pick('by', 'Colour', [['split', 'Split'], ['source', 'Source'], ['capture', 'Lab or field']])}</div></div>
    <div class="eda-cols">
      <div>
        <div class="figs">${parts.map((p, i) => `<span><i class="sw" style="background:var(${colours[i]})"></i><b>${pct(sum(rows.map((r) => r[by][i])), total, 0)}</b> ${p}</span>`).join('')}</div>
        ${table(['Class', '<span class="sr">Bar</span>', [isBatch ? 'Pairs' : 'Images', 'num'], ['Share', 'num'], [last[0], 'num']], body, { cls: 'dist' })}
      </div>
      <div class="eda-side">
        <section><h3>Check these</h3>${found.map((f) => `<button class="find-i" data-act="eda_find" data-id="${f.id}" aria-pressed="${f === marked}"><b>${f.value}</b><span>${esc(f.label)}</span></button>`).join('')}</section>
        ${shareBar('Question type', questions)}
        ${shareBar('Health', [['Diseased', total - healthy - unknown], ['Healthy', healthy], ...(unknown ? [['Unknown', unknown]] : [])])}
      </div>
    </div></section>`;
}
