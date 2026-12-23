// ================= Activity: who changed what, from what to what, and why =================
function activityState() { return (S.activity ||= { who: '', q: '', sel: null }); }
const isPerson = (by) => by.startsWith('reviewer');
const WHO = [['', 'Everyone'], ['person', 'Reviewers'], ['pipeline', 'Pipeline']];
function activityRows() {
  const st = activityState(), q = st.q.trim().toLowerCase();
  return ACTIVITY.filter((e) => (!st.who || (st.who === 'person') === isPerson(e.by))
    && (!q || [e.by, e.did, e.on, e.run].some((x) => x?.toLowerCase().includes(q))));
}
// Blind audit answers stay sealed until every pair is graded, so the log cannot sway the next grader.
const shown = (e, value) => (e.sealed && auditLeft() ? 'Hidden until the audit ends' : value || 'None');
const actorMark = (by) => (isPerson(by) ? '<i class="ph ph-user"></i>' : `<i class="hue" data-hue="${hueOf({ actor: by })}"></i>`);

ACTIONS.ac_who = (el) => { Object.assign(activityState(), { who: el.dataset.id, sel: null }); };
ACTIONS.ac_q = (el) => { Object.assign(activityState(), { q: el.value, sel: null }); };
ACTIONS.ac_sel = (el) => { activityState().sel = +el.dataset.id; };

function activityRow(e, selected) {
  return `<button class="act log" data-act="ac_sel" data-id="${e.seq}" aria-pressed="${selected}">${actorMark(e.by)}<b>${esc(e.by)}</b>
    <span class="act-text">${esc(e.did)} <span class="obj">${esc(e.on)}</span></span><span class="act-side">${esc(e.t)}</span></button>`;
}
function activityDetail(e) {
  const same = ACTIVITY.filter((x) => x.on === e.on);
  const part = (title, body) => `<section class="why"><h3>${title}</h3>${body}</section>`;
  return `
    <div><h2 class="step-name">${esc(e.on)}</h2><p class="sub">${esc(e.by)} ${esc(e.did)} this item</p></div>
    <dl class="facts"><div><dt>When</dt><dd>${esc(e.day)}<br>${esc(e.t)}</dd></div><div><dt>By</dt><dd>${isPerson(e.by) ? 'Reviewer' : 'Pipeline'}</dd></div><div><dt>Entry</dt><dd>${e.seq}</dd></div></dl>
    ${part('Before', `<p>${esc(shown(e, e.from))}</p>`)}
    ${part('After', `<p>${esc(shown(e, e.to))}</p>`)}
    ${e.why && !(e.sealed && auditLeft()) ? part('Reason', `<p>${esc(e.why)}</p>`) : ''}
    ${e.run ? part('Run', `<p>${runRef(e.run)}</p>`) : ''}
    ${part(`${same.length} ${same.length === 1 ? 'change' : 'changes'} to this item`, same.map((x) => `<button class="hist" data-act="ac_sel" data-id="${x.seq}" aria-pressed="${x === e}">
      ${actorMark(x.by)}<span>${esc(x.by)} ${esc(x.did)}</span><span class="act-side">${x.day === 'Yesterday' || x.day === '2 days ago' ? `${x.day} ` : ''}${esc(x.t)}</span></button>`).join(''))}`;
}

SCREENS.activity = {
  title: 'Activity',
  panes: true,
  render() {
    const st = activityState(), rows = activityRows();
    const picked = ACTIVITY.find((e) => e.seq === st.sel);
    const days = [...new Set(rows.map((e) => e.day))];
    const list = `
      ${head('Activity', 'Changes to the dataset')}
      <div class="row"><div class="chips">${WHO.map(([id, label]) => `<button class="chip" data-act="ac_who" data-id="${id}" aria-pressed="${st.who === id}">${label}</button>`).join('')}</div>
        <span class="spacer"></span><input class="input" data-input="ac_q" data-live value="${esc(st.q)}" aria-label="Filter by item, run or name" placeholder="Item, run or name"></div>
      <div>${days.map((d) => `<div class="act-phase">${d}</div>${rows.filter((e) => e.day === d).map((e) => activityRow(e, e === picked)).join('')}`).join('') || noData(ACTIVITY.length ? 'No items match this filter.' : 'No changes yet')}</div>
      ${endpointList([['GET', `${API}/activity`, 'This list'], ['GET', `${API}/activity?item_id={item_id}`, 'Changes to one item']])}`;
    return pane('Activity', list, `<span>${rows.length} of ${ACTIVITY.length} changes</span>`, 'p-story')
      + pane('Change', picked ? activityDetail(picked) : '<p class="muted">Select a change.</p>', '', 'p-step');
  }
};
