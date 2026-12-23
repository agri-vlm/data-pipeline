// ================= New batch: a person selects the data, then starts the run =================
const CALLS_PER_PAIR = 5;   // one translation, three judges and Jev
const cropsOf = () => [...new Set(CLASSES.map((c) => c.crop))];
function newBatchState() { return (S.newBatch ||= { sources: SOURCES.map((s) => s.name), crops: cropsOf(), n: '500' }); }

// English pairs of one crop in one source, shared out by its images.
function pairsIn(source, crop) {
  const images = sum(classStats(source.name).filter((c) => c.crop === crop).map((c) => c.n));
  return Math.round((source.pairs * images) / source.images);
}
const pairsOf = (sources, crops) => sum(SOURCES.filter((s) => sources.includes(s.name)).flatMap((s) => crops.map((c) => pairsIn(s, c))));

const toggle = (list, id) => (list.includes(id) ? list.filter((x) => x !== id) : [...list, id]);
ACTIONS.nb_toggle = (el) => { const st = newBatchState(), { key, id } = el.dataset; st[key] = toggle(st[key], id); };
ACTIONS.nb_n = (el) => { newBatchState().n = el.value; };
ACTIONS.nb_start = () => {
  const n = Number(newBatchState().n), id = `batch_2026-12_${batchRuns().filter((r) => r.batch.startsWith(BATCH_ID)).length + 1}`;
  startRun({ name: 'Translation', batch: id, size: `${fmt(n)} pairs`, steps: translationSteps(n), then: () => ({ name: 'Validation', batch: id, size: `${fmt(n)} pairs`, steps: validationSteps(n) }) });
};

SCREENS.newbatch = {
  title: 'New batch',
  parent: ['report', 'Batches'],
  render() {
    const st = newBatchState(), n = Number(st.n), found = pairsOf(st.sources, st.crops), bad = !Number.isInteger(n) || n < 1 || n > found;
    const policy = RUNS.find((r) => r.policy);
    const chips = (key, items) => `<div class="chips">${items.map(([id, label, count]) => `<button type="button" class="chip" data-act="nb_toggle" data-key="${key}" data-id="${id}" aria-pressed="${st[key].includes(id)}">${label}<span class="n">${fmt(count)}</span></button>`).join('')}</div>`;
    const crops = cropsOf().map((c) => [c, pairsOf(st.sources, [c])]), max = Math.max(...crops.map((c) => c[1]), 1);
    const none = '<span class="muted">–</span>', stat = (value, label) => `<div class="stat"><b>${bad ? none : value}</b><span>${label}</span></div>`;
    return `${head('New batch', '', `<button class="btn primary" data-act="nb_start" ${bad ? 'disabled' : ''}><i class="ph ph-play"></i>Start batch</button>`)}
      <div class="stats three">${stat(fmt(n), 'pairs in this batch')}${stat(fmt(n * CALLS_PER_PAIR), 'model calls, before repairs')}${stat(`$${(n * COST_PER_PAIR).toFixed(2)}`, 'estimated cost')}</div>
      <div class="cols">
        <div class="wide">${card('Data', `<div class="add-form">
          <section class="field">Sources${chips('sources', SOURCES.map((s) => [s.name, esc(s.name), s.pairs]))}</section>
          <section class="field">Crops${chips('crops', crops.map(([c, k]) => [c, words(c), k]))}</section>
          <label class="field">Pairs<input class="input" type="number" min="1" max="${found}" value="${esc(st.n)}" data-input="nb_n" data-live aria-invalid="${bad}"><span class="${bad ? 'msg' : 'hint'}">${found ? `A whole number from 1 to ${fmt(found)}` : 'Select a source and a crop.'}</span></label>
          </div>`)}
          ${card('Config', `<dl class="props"><dt>Policy</dt><dd>${policy.policy}</dd><dt>From</dt><dd>${runRef(policy.id)}</dd></dl>`)}</div>
        <div class="narrow">${card('Pairs for each crop', `<div class="vals short">${crops.map(([c, k]) => {
          const on = !bad && st.crops.includes(c);
          return `<div><span class="ln"><span>${words(c)}</span><b>${on ? fmt(Math.round((n * k) / found)) : none}</b></span><span class="dist-bar" style="width:${(k / max) * 100}%"><i style="flex:1;background:var(${on ? '--blue' : '--line-2'})"></i></span></div>`;
        }).join('')}</div>`)}</div>
      </div>
      ${endpointList([['GET', `${API}/pairs/count`, 'Pairs that match the sources and crops'], ['POST', `${API}/generation/runs`, 'Translate a batch: sources, crops, number of pairs, policy_version'], ['POST', `${API}/validation/runs`, 'Validate the batch when its translation ends']])}`;
  }
};
