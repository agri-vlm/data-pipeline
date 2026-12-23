// ================= Class distribution: source images on the dashboard, translated pairs in a batch =================
// Every figure is derived from CLASSES in data.js.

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
