// ================= Dashboard: the batch and its runs, one selected at a time =================
function batchOverview() {
  const gates = GATES.map(gateView), passed = gates.filter((g) => g.state === 'PASS').length;
  const eligible = OUTCOMES[0][1] + OUTCOMES[1][1];
  const kinds = backlog(), waiting = kinds.reduce((sum, k) => sum + k[1], 0);
  const line = (name, value, to) => `<${to ? `a href="#/${to}"` : 'span'} class="ln"><span>${name}</span><span class="v">${value}</span></${to ? 'a' : 'span'}>`;
  const squares = [
    square('Pairs ready to release', `
      <span class="big">${fmt(eligible)}</span>
      <span class="bar thin" role="img" aria-label="${OUTCOMES.map(([k, n]) => `${k} ${n}`).join(', ')}">${OUTCOMES.map(([, n, c]) => `<span style="flex:${n};background:var(${c})"></span>`).join('')}</span>
      ${OUTCOMES.map(([k, n, c]) => line(`<i class="sw" style="background:var(${c})"></i>${k.charAt(0) + k.slice(1).toLowerCase()}`, fmt(n))).join('')}`,
    `<span>of ${fmt(PAIRS_TOTAL)} pairs</span><span class="spacer"></span>${pct(eligible, PAIRS_TOTAL)}`),
    square('Release gates', gates.map((g) => line(`${g.id} ${esc(g.name)}`, g.state.toLowerCase(), g.go)).join(''), `<span>${passed} of ${gates.length} passed</span><span class="spacer"></span><a href="#/report">Batch report</a>`),
    square('Waiting for a person', kinds.map(([k, n, to]) => line(k, n, to)).join(''), `<span>${waiting} items</span><span class="spacer"></span><a href="#/queue">Open queue</a>`),
    square('Services', SERVICES.map((s) => line(esc(s.name), s.state.toLowerCase(), s.to)).join(''), `<span>${SERVICES.filter((s) => s.state === 'DOWN').length} down</span><span class="spacer"></span>checked 30s ago`),
    square('Sources', SOURCES.map((s) => line(s.name, fmt(s.images), 'sources')).join(''), `<span>${fmt(SOURCES.reduce((sum, s) => sum + s.images, 0))} images</span><span class="spacer"></span><a href="#/sources">Rows</a>`)
  ];
  return `${head('batch_2026-12', 'Release is blocked until every required gate passes')}<div class="sqs">${squares.join('')}</div>`;
}
function batchSquare(selected) {
  const passed = GATES.map(gateView).filter((g) => g.state === 'PASS').length;
  const waiting = backlog().reduce((sum, k) => sum + k[1], 0);
  return square('batch_2026-12', `<dl class="props"><dt>pairs</dt><dd>${fmt(PAIRS_TOTAL)}</dd><dt>gates</dt><dd>${passed} of ${GATES.length} passed</dd></dl>`,
    `${stIcon('wait')}<span>blocked</span><span class="spacer"></span>${waiting} to review`, `data-act="run_open" data-id="" aria-pressed="${selected}"`);
}

SCREENS.dashboard = {
  title: 'Dashboard',
  panes: true,
  render() {
    const run = runById(runsState().sel);
    const list = `<div class="sqs one">${batchSquare(!run)}${RUNS.map((r) => runSquare(r, r === run)).join('')}</div>`;
    return pane('Batch and runs', list, `<span>${RUNS.length} runs</span>`, 'p-list') + (run ? runPanes(run) : pane('Batch', batchOverview(), '', 'p-story'));
  },
  mount: paintRun,
  unmount() { Object.assign(runsState(), { cursor: null, playing: false }); }
};
