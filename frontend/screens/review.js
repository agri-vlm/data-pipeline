// ================= Translation reviews =================
function loadSavedReviewer() {
  try { return localStorage.getItem('reviewer_id') || ''; } catch (_) { return ''; }
}
function saveReviewer(id) {
  try { localStorage.setItem('reviewer_id', id); } catch (_) { /* ignore storage errors */ }
}

function formatIsoTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}

function hasBlockingFlags(review) {
  return review.evidence.pair.rule_flags.some(flag => flag.severity === 'blocking');
}

class ReviewStore {
  items = [];
  total = 0;
  countsByKind = {};
  recent = [];
  limit = 50;
  offset = 0;
  filters = { kind: '', priority: '', run: '' };
  current = null;
  currentId = '';
  pending = '';
  error = '';
  disabledMessage = '';
  submitting = false;
  submitError = '';
  fieldErrors = [];
  reviewer = loadSavedReviewer();
  drafts = {};
  imageFailed = {};
  revision = 0;

  totalPending() {
    return Object.values(this.countsByKind).reduce((sumCount, n) => sumCount + (Number(n) || 0), 0);
  }

  draftFor(review) {
    if (!review) return { edit: false, qVi: '', aVi: '', note: '' };
    const pair = review.evidence?.pair || {};
    return (this.drafts[review.review_id] ||= {
      edit: false,
      qVi: pair.question_vietnamese ?? '',
      aVi: pair.answer_vietnamese ?? '',
      note: ''
    });
  }

  buildQuery(params) {
    const search = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== '' && value !== null && value !== undefined) search.set(key, String(value));
    });
    const qs = search.toString();
    return qs ? `?${qs}` : '';
  }

  async request(path, options = {}) {
    const response = await fetch(`${SERVER}${API}${path}`, options);
    const data = await response.json().catch(() => null);
    if (!response.ok || data === null) {
      const detail = data?.detail;
      const error = new Error(typeof detail === 'string' ? detail : 'Check the fields below and try again.');
      error.status = response.status;
      if (Array.isArray(detail)) {
        error.fieldErrors = detail.map(issue => issue.rule ? issue : {
          field: issue.loc?.at(-1), details: [issue.msg]
        });
      }
      throw error;
    }
    return data;
  }

  showLoadError(error) {
    if (error.status === 503) this.disabledMessage = error.message;
    else this.error = error instanceof TypeError ? `Cannot connect to the review API at ${SERVER}.` : error.message;
  }

  async loadQueue() {
    const rev = ++this.revision;
    this.pending = 'Loading review queue';
    this.items = [];
    this.recent = [];
    this.disabledMessage = '';
    this.error = '';
    render();
    try {
      const pendingQuery = this.buildQuery({
        run_id: this.filters.run,
        kind: this.filters.kind,
        priority: this.filters.priority,
        status: 'pending',
        limit: this.limit,
        offset: this.offset
      });
      const resolvedQuery = this.buildQuery({
        run_id: this.filters.run,
        status: 'resolved',
        limit: 10,
        offset: 0
      });
      const [pendingData, resolvedData, runs] = await Promise.all([
        this.request(`/validation/reviews${pendingQuery}`),
        this.request(`/validation/reviews${resolvedQuery}`).catch(() => ({ items: [] })),
        pipeline.request('/runs').catch(() => null)
      ]);
      if (rev !== this.revision) return;
      if (runs) pipeline.runs = runs;
      this.items = Array.isArray(pendingData.items) ? pendingData.items : [];
      this.total = Number(pendingData.total) || 0;
      this.countsByKind = pendingData.counts_by_kind || {};
      this.recent = Array.isArray(resolvedData.items) ? resolvedData.items : [];
      if (!this.items.length && this.offset && this.total) {
        this.offset = Math.floor((this.total - 1) / this.limit) * this.limit;
        return this.loadQueue();
      }
    } catch (err) {
      if (rev === this.revision) this.showLoadError(err);
    } finally {
      if (rev === this.revision) {
        this.pending = '';
        render();
      }
    }
  }

  async loadReview(reviewId) {
    const rev = ++this.revision;
    this.currentId = reviewId;
    this.current = null;
    this.pending = 'Loading review item';
    this.disabledMessage = '';
    this.error = '';
    this.submitError = '';
    this.fieldErrors = [];
    render();
    try {
      const needQueue = !this.items.some((item) => item.review_id === reviewId);
      const pendingQuery = this.buildQuery({
        run_id: this.filters.run,
        kind: this.filters.kind,
        priority: this.filters.priority,
        status: 'pending',
        limit: this.limit,
        offset: this.offset
      });
      const [review, pendingData] = await Promise.all([
        this.request(`/validation/reviews/${encodeURIComponent(reviewId)}`),
        needQueue ? this.request(`/validation/reviews${pendingQuery}`).catch(() => null) : Promise.resolve(null)
      ]);
      if (rev !== this.revision) return;
      this.current = review;
      this.currentId = review.review_id;
      this.draftFor(review);
      if (pendingData && Array.isArray(pendingData.items)) {
        this.items = pendingData.items;
        this.total = Number(pendingData.total) || 0;
        this.countsByKind = pendingData.counts_by_kind || {};
      }
    } catch (err) {
      if (rev === this.revision) this.showLoadError(err);
    } finally {
      if (rev === this.revision) {
        this.pending = '';
        render();
      }
    }
  }

  async openFirstPending() {
    if (this.pending || this.disabledMessage) return;
    if (!this.items.length) await this.loadQueue();
    if (this.items.length) {
      this.openReview(this.items[0].review_id);
    } else if (!this.disabledMessage && !this.error) {
      toast('No pending reviews match this filter');
    }
  }

  openReview(reviewId) {
    go(`qa_validation?id=${encodeURIComponent(reviewId)}`);
  }

  openQueue(filters = {}) {
    go('queue' + this.buildQuery({ ...this.filters, ...filters }));
  }

  openAdjacent(step) {
    if (this.pending || this.submitting) return;
    const idx = this.items.findIndex((item) => item.review_id === this.currentId);
    if (idx < 0) {
      if (step > 0 && this.items.length) this.openReview(this.items[0].review_id);
      return;
    }
    const target = this.items[idx + step];
    if (target) this.openReview(target.review_id);
  }

  async submitDecision(action) {
    const review = this.current;
    if (!review || review.label || this.submitting || this.pending || this.disabledMessage) return;
    const draft = this.draftFor(review);
    const reviewer = this.reviewer.trim();
    const note = draft.note.trim();

    this.submitError = '';
    this.fieldErrors = [];

    if (!reviewer) {
      this.submitError = 'Reviewer ID is required.';
      render();
      document.querySelector('[data-input="qa_reviewer"]')?.focus();
      return;
    }
    if (action === 'accept' && hasBlockingFlags(review)) {
      this.submitError = 'Cannot accept a pair with blocking rule flags. Edit or reject instead.';
      render();
      return;
    }
    if (action === 'reject' && !note) {
      this.submitError = 'Note is required to reject a review item.';
      render();
      document.querySelector('[data-input="qa_note"]')?.focus();
      return;
    }
    const payload = { action, reviewer };
    if (note) payload.note = note;
    if (action === 'edit') {
      payload.question_vietnamese = draft.qVi;
      payload.answer_vietnamese = draft.aVi;
    }

    this.submitting = true;
    render();
    try {
      await this.request(`/validation/reviews/${encodeURIComponent(review.review_id)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      delete this.drafts[review.review_id];
      const pairLabel = review.display_id || review.target_ids?.[0] || review.review_id;
      const actionLabel = action === 'accept' ? 'Accepted' : action === 'edit' ? 'Edited and accepted' : 'Rejected';
      toast(`${pairLabel}: ${actionLabel}`);

      if (this.current !== review || route() !== 'qa_validation') {
        if (route() === 'dashboard') pipeline.loadRuns();
        if (route() === 'queue') this.loadQueue();
        return;
      }
      pipeline.run = pipeline.verdicts = null;
      this.current = null;
      await this.loadQueue();
      if (route() !== 'qa_validation' || this.currentId !== review.review_id) return;
      if (this.items.length && !this.error && !this.disabledMessage) {
        this.openReview(this.items[0].review_id);
      } else {
        this.openQueue();
      }
    } catch (err) {
      this.submitError = err.message;
      this.fieldErrors = err.fieldErrors || [];
    } finally {
      this.submitting = false;
      render();
    }
  }
}

const reviews = new ReviewStore();

function queueCount() {
  return pipeline.runs.reduce((total, run) => total + (run.counts_by_status.pending || 0), 0);
}

// ================= Queue =================
ACTIONS.q_kind = (el) => reviews.openQueue({ kind: el.dataset.id });
ACTIONS.q_p = (el) => reviews.openQueue({ priority: el.value });
ACTIONS.q_run = (el) => reviews.openQueue({ run: el.value });
ACTIONS.q_refresh = () => { reviews.loadQueue(); };
ACTIONS.q_prev = () => { reviews.offset = Math.max(0, reviews.offset - reviews.limit); reviews.loadQueue(); };
ACTIONS.q_next_page = () => {
  if (reviews.offset + reviews.limit < reviews.total) {
    reviews.offset += reviews.limit;
    reviews.loadQueue();
  }
};
ACTIONS.q_open_review = (el) => { reviews.openReview(el.dataset.id); };
function openNext() { reviews.openFirstPending(); }
ACTIONS.q_next = openNext;
KEYS.queue = { n: openNext };

function renderDisabledNotice() {
  return `<div class="card card-b" role="alert">
    <div class="row"><i class="ph ph-warning-circle" style="font-size:20px;color:var(--warn)"></i><b>Human review unavailable</b></div>
    <p class="muted" style="margin:8px 0 12px">${esc(reviews.disabledMessage)}</p>
    <button class="btn" data-act="${route() === 'queue' ? 'q_refresh' : 'qa_retry'}"><i class="ph ph-arrow-clockwise"></i>Retry</button>
  </div>`;
}

function reviewCard(item) {
  const pair = item.evidence?.pair || {};
  const pairId = item.target_ids?.[0] || pair.pair_id || item.review_id;
  const reason = pair.rule_flags.map(flag => flag.rule).join(', ') || pair.judge_votes.find(vote => vote.vote !== 'pass')?.reason;
  const blocking = hasBlockingFlags(item);
  const summary = reason || pair.repair_feedback || 'Check the judge votes';
  const preview = pair.answer_vietnamese || pair.question_vietnamese || '';
  return square(
    esc(item.display_id || pairId),
    `<span class="reason">${esc(summary)}</span>
      <dl class="props"><dt>Type</dt><dd>${esc(kindName(item.kind))}</dd><dt>Run</dt><dd>${esc(item.run_id)}</dd>${item.display_id ? `<dt>Pair</dt><dd title="${esc(pairId)}">${esc(compactId(pairId))}</dd>` : ''}</dl>
      ${preview ? `<span class="quote">${esc(preview)}</span>` : ''}`,
    `<span class="${item.priority === 'P0' ? 'urgent' : ''}">${esc(item.priority)}</span>${blocking ? tag('BLOCKED') : ''}<span class="spacer"></span>${Math.max(0, Math.floor((Date.now() - Date.parse(item.created_at)) / 60000))} min in queue`,
    `data-act="q_open_review" data-id="${esc(item.review_id)}"`
  );
}

SCREENS.queue = {
  title: 'Queue',
  unmount() {
    reviews.revision++;
    reviews.pending = '';
  },
  mount(page, first) {
    const params = new URLSearchParams(location.hash.split('?')[1]);
    const filters = { run: params.get('run') || '', kind: params.get('kind') || '', priority: params.get('priority') || '' };
    const changed = Object.keys(filters).some(key => filters[key] !== reviews.filters[key]);
    if (!first && !changed) return;
    if (changed) reviews.offset = 0;
    reviews.filters = filters;
    reviews.loadQueue();
  },
  render() {
    const st = reviews.filters;
    const kinds = ['', 'qa_validation'];
    const kindCount = k => k ? reviews.countsByKind[k] || 0 : reviews.totalPending();
    const runOptions = ['', ...new Set([
      ...pipeline.runs.map((r) => r.run_id),
      ...reviews.items.map((r) => r.run_id),
      st.run
    ].filter(Boolean))];
    const startIdx = reviews.total ? reviews.offset + 1 : 0;
    const endIdx = Math.min(reviews.offset + reviews.items.length, reviews.total);
    const hasPrev = reviews.offset > 0;
    const hasNext = reviews.offset + reviews.limit < reviews.total;

    return `
      ${head('Queue', 'Highest priority first',
        `<div class="row">
          <button class="btn sm" data-act="q_refresh" ${reviews.pending ? 'disabled' : ''}><i class="ph ph-arrow-clockwise"></i>Refresh</button>
          <button class="btn primary" data-act="q_next" ${reviews.items.length && !reviews.disabledMessage ? '' : 'disabled'}><i class="ph ph-arrow-right"></i>Next<span class="kbd">N</span></button>
        </div>`)}
      ${reviews.disabledMessage ? renderDisabledNotice() : `
      <div class="row">
        <div class="chips">${kinds.map((k) => `<button class="chip" data-act="q_kind" data-id="${k}" aria-pressed="${st.kind === k}">${k ? `<i class="ph ${KIND_ICON[k]}"></i>${REVIEW_LABEL[k]}` : 'All'}<span class="n">${kindCount(k)}</span></button>`).join('')}</div>
        <span class="spacer"></span>
        <label class="row small muted">Run<select class="input" data-change="q_run" aria-label="Filter by run">${runOptions.map((r) => opt(r, st.run, r || 'All')).join('')}</select></label>
        <label class="row small muted">Priority<select class="input" data-change="q_p" aria-label="Filter by priority">${['', 'P0', 'P1', 'P2'].map((p) => opt(p, st.priority, p || 'All')).join('')}</select></label>
      </div>
      ${reviews.error ? `<p role="alert" class="msg">${esc(reviews.error)}</p>` : ''}
      ${reviews.pending ? `<p role="status" class="muted small">${esc(reviews.pending)}...</p>` : ''}
      ${reviews.items.length ? `<div class="sqs">${reviews.items.map(reviewCard).join('')}</div>` : (!reviews.pending ? noData(reviews.totalPending() ? 'No items match this filter.' : 'No items to review') : '')}
      ${reviews.total > 0 ? `<div class="review-paging">
        <span class="small muted">Showing ${fmt(startIdx)}-${fmt(endIdx)} of ${fmt(reviews.total)}</span>
        <div class="row">
          <button class="btn sm" data-act="q_prev" ${hasPrev && !reviews.pending ? '' : 'disabled'}>Previous</button>
          <button class="btn sm" data-act="q_next_page" ${hasNext && !reviews.pending ? '' : 'disabled'}>Next page</button>
        </div>
      </div>` : ''}
      ${reviews.recent.length ? card('Recent decisions', `<div class="timeline">${reviews.recent.map((d) => {
        const pairId = d.target_ids?.[0] || d.review_id;
        const verdict = (d.label || 'RESOLVED').toUpperCase();
        return `<div class="ev"><i class="ph ph-check"></i><span><button class="linkbtn" data-act="q_open_review" data-id="${esc(d.review_id)}">${esc(pairId)}</button>${d.display_id ? ` <span class="muted small">${esc(d.display_id)}</span>` : ''} ${tag(verdict)}${d.edited_pair ? ` ${tag('EDITED')}` : ''}<div class="small muted">${esc(formatIsoTime(d.labeled_at))}${d.reviewer ? `, ${esc(d.reviewer)}` : ''}${d.note ? ` — ${esc(d.note)}` : ''}</div></span></div>`;
      }).join('')}</div>`) : ''}
      `}`;
  }
};

// ================= Image pair (link_pair) =================
function decideLink(verdict) { const it = openItem('link_pair'); if (it) settle(it, verdict); }
ACTIONS.lp = (el) => decideLink(el.dataset.v);
ACTIONS.lp_pts = () => { S.lpHidePts = !S.lpHidePts; };
KEYS.link_pair = { 1: () => decideLink('SAME LEAF'), 2: () => decideLink('DIFFERENT LEAF'), 3: () => decideLink('UNSURE') };

SCREENS.link_pair = {
  title: 'Image pair', parent: ['queue', 'Queue'],
  render() {
    const it = openItem('link_pair');
    if (!it) return head('Image pair') + emptyState('No image pairs to review');
    const [a, b] = it.id.split(' ↔ ');
    const sp = it.why.match(/TRAIN|VAL|TEST/g) || [];
    const sa = sp[0], sb = sp[1] || sp[0];
    const m = (it.why.match(/(\d+) matches/) || [])[1];
    const pic = (id, split, rot) => `<figure style="margin:0;display:flex;flex-direction:column;gap:8px"><div class="pic" style="height:300px">${leaf(240, { points: !S.lpHidePts, rotate: rot, alt: id })}</div><figcaption class="row">${ref(id)}${tag(split)}</figcaption></figure>`;
    return `
      ${reviewHead(it, 'Same leaf?')}
      <div class="cols">
        <div class="wide">${card('Compare', `<div class="grid g2">${pic(a, sa, 0)}${pic(b, sb, 12)}</div>`,
          `<button class="btn sm" data-act="lp_pts" aria-pressed="${!S.lpHidePts}"><i class="ph ph-${S.lpHidePts ? 'eye-slash' : 'eye'}"></i>Matching points</button>`)}</div>
        <div class="narrow">${card('Evidence', `<dl class="kv" style="grid-template-columns:100px 1fr">
            <dt>XFeat</dt><dd><b class="big">${m}</b> matching points<div class="small muted">A review is necessary from 40 to 159</div></dd>
            <dt>Splits</dt><dd>${tag(sa)} ${tag(sb)}</dd>
            <dt>Sources</dt><dd>${esc((it.sources || []).join(', ') || 'Not known')}</dd></dl>`)}
          ${card('Effect', `<dl class="kv" style="grid-template-columns:100px 1fr">
            <dt>Same leaf</dt><dd>Put the images in one group${sa !== sb ? '. Hold the newer image' : ''}</dd>
            <dt>Different</dt><dd>Remove the link</dd>
            <dt>Unsure</dt><dd>Send to a second reviewer</dd></dl>`)}</div>
      </div>
      <div class="decide"><span class="spacer"></span>
        <button class="btn primary" data-act="lp" data-v="SAME LEAF"><i class="ph ph-link"></i>Same leaf<span class="kbd">1</span></button>
        <button class="btn" data-act="lp" data-v="DIFFERENT LEAF"><i class="ph ph-link-break"></i>Different<span class="kbd">2</span></button>
        <button class="btn" data-act="lp" data-v="UNSURE"><i class="ph ph-question"></i>Unsure<span class="kbd">3</span></button></div>`;
  }
};

// ================= Quarantine =================
ACTIONS.qr = (el) => { const it = openItem('quarantine'); if (it) settle(it, el.dataset.v); };
SCREENS.quarantine = {
  title: 'Quarantine', parent: ['queue', 'Queue'],
  render() {
    const it = openItem('quarantine');
    if (!it) return head('Quarantine') + emptyState('No held images to review');
    const pic = ({ id, split, note }, i) => `<figure style="margin:0;display:flex;flex-direction:column;gap:8px"><div class="pic" style="height:220px">${leaf(180, { rotate: i * 9, alt: id })}</div><figcaption><div class="row">${ref(id)}${tag(split)}</div><div class="small muted">${esc(note)}</div></figcaption></figure>`;
    // `links` holds the images that the held image matches: { id, split, points }.
    const [a, b] = it.links.map((x) => ({ ...x, note: `${x.points} matching points` }));
    return `
      ${reviewHead(it, `${esc(it.id)} matches two splits`)}
      ${card('Compare', `<div class="grid g3">${[a, { id: it.id, split: 'HELD', note: 'Held image' }, b].map(pic).join('')}</div>`)}
      <div class="decide"><span class="muted small">You cannot move a frozen TEST image</span><span class="spacer"></span>
        <button class="btn primary" data-act="qr" data-v="SAME LEAF"><i class="ph ph-scissors"></i>Keep with ${esc(a.id)}, remove link to ${esc(b.id)}</button>
        <button class="btn" data-act="qr" data-v="RELEASED"><i class="ph ph-lock-simple-open"></i>Release ${esc(it.id)}</button></div>`;
  }
};

// ================= Translation review (qa_validation) =================
ACTIONS.qa_accept = () => { reviews.submitDecision('accept'); };
ACTIONS.qa_reject = () => { reviews.submitDecision('reject'); };
ACTIONS.qa_save_edit = () => { reviews.submitDecision('edit'); };
const reviewLightbox = document.createElement('dialog');
reviewLightbox.className = 'review-lightbox';
reviewLightbox.addEventListener('click', (e) => { if (e.target === reviewLightbox) reviewLightbox.close(); });
document.body.append(reviewLightbox);

ACTIONS.qa_zoom = (el) => {
  const src = el.dataset.src;
  const label = el.dataset.label || 'Evidence image';
  if (!src) return;
  reviewLightbox.innerHTML = `<header><h2>${esc(label)}</h2><button class="ib" data-act="qa_zoom_close" aria-label="Close"><i class="ph ph-x"></i></button></header>
    <img src="${esc(src)}" alt="${esc(label)}">`;
  reviewLightbox.showModal();
};
ACTIONS.qa_zoom_close = () => { reviewLightbox.close(); };

ACTIONS.qa_prev = () => { reviews.openAdjacent(-1); };
ACTIONS.qa_next = () => { reviews.openAdjacent(1); };
ACTIONS.qa_edit = () => {
  const review = reviews.current;
  if (!review || review.label || reviews.submitting) return;
  const draft = reviews.draftFor(review);
  draft.edit = true;
  reviews.submitError = '';
  reviews.fieldErrors = [];
};
ACTIONS.qa_cancel = () => {
  const review = reviews.current;
  if (!review || review.label || reviews.submitting) return;
  const pair = review.evidence?.pair || {};
  const draft = reviews.draftFor(review);
  draft.edit = false;
  draft.qVi = pair.question_vietnamese ?? '';
  draft.aVi = pair.answer_vietnamese ?? '';
  reviews.submitError = '';
  reviews.fieldErrors = [];
};
ACTIONS.qa_q_vi = (el) => {
  const review = reviews.current;
  if (review) reviews.draftFor(review).qVi = el.value;
};
ACTIONS.qa_a_vi = (el) => {
  const review = reviews.current;
  if (review) reviews.draftFor(review).aVi = el.value;
};
ACTIONS.qa_note = (el) => {
  const review = reviews.current;
  if (review) reviews.draftFor(review).note = el.value;
};
ACTIONS.qa_reviewer = (el) => {
  reviews.reviewer = el.value;
  saveReviewer(el.value);
};
ACTIONS.qa_retry = () => {
  if (reviews.currentId) reviews.loadReview(reviews.currentId);
  else reviews.openFirstPending();
};

KEYS.qa_validation = {
  a: () => {
    const review = reviews.current;
    if (!review || reviews.submitting || reviews.draftFor(review).edit || hasBlockingFlags(review)) return;
    reviews.submitDecision('accept');
  },
  e: () => {
    const review = reviews.current;
    if (!review || reviews.submitting || reviews.draftFor(review).edit) return;
    ACTIONS.qa_edit();
  },
  r: () => {
    const review = reviews.current;
    if (!review || reviews.submitting || reviews.draftFor(review).edit) return;
    reviews.submitDecision('reject');
  },
  p: () => {
    if (!reviews.submitting) reviews.openAdjacent(-1);
  },
  n: () => {
    if (!reviews.submitting) reviews.openAdjacent(1);
  },
  escape: () => {
    const review = reviews.current;
    if (review && reviews.draftFor(review).edit && !reviews.submitting) ACTIONS.qa_cancel();
  }
};

function renderRuleFlags(pair) {
  const flags = Array.isArray(pair.rule_flags) ? pair.rule_flags : [];
  if (!flags.length) return '<span class="muted small">No rule flags</span>';
  return `<div class="timeline">${flags.map((flag) => {
    const sev = String(flag.severity || 'warning').toUpperCase();
    const details = Array.isArray(flag.details) ? flag.details.join(', ') : String(flag.details || '');
    return `<div class="ev">${tag(sev === 'BLOCKING' ? 'BLOCKED' : sev)}<span><b>${esc(flag.rule)}</b>${flag.field ? ` <span class="muted">(${esc(flag.field)})</span>` : ''}${details ? `<div class="small muted">${esc(details)}</div>` : ''}</span></div>`;
  }).join('')}</div>`;
}

function renderReviewJudges(pair) {
  if (pair.judges_skipped) return '<p>A blocking rule prevented the judges from voting.</p>';
  return `<div class="run-judges"><ul>${pair.judge_votes.map(renderJudge).join('')}</ul></div>`;
}

function renderRepairComparison(pair, previousPair) {
  const feedback = pair.repair_feedback || pair.validation_feedback || '';
  if (!previousPair && !feedback) return '';
  const diffBlock = (label, before, after) => {
    if ((before ?? '') === (after ?? '')) return '';
    return `<div style="margin-bottom:10px"><div class="small muted" style="margin-bottom:4px">${esc(label)}</div>
      <div class="diff"><span class="del">${esc(before || '(empty)')}</span></div>
      <div class="diff" style="margin-top:4px"><span class="add">${esc(after || '(empty)')}</span></div></div>`;
  };
  const qDiff = previousPair ? diffBlock('Vietnamese question', previousPair.question_vietnamese, pair.question_vietnamese) : '';
  const aDiff = previousPair ? diffBlock('Vietnamese answer', previousPair.answer_vietnamese, pair.answer_vietnamese) : '';
  return card('Repair comparison', `
    ${qDiff}${aDiff}
    ${previousPair && !qDiff && !aDiff ? '<p class="muted small">No text changes from previous attempt.</p>' : ''}
    ${feedback ? `<div class="small"><b>Repair feedback:</b> ${esc(feedback)}</div>` : ''}
  `);
}

function renderTerms(terms) {
  const entries = terms && typeof terms === 'object' ? Object.entries(terms) : [];
  if (!entries.length) return '<span class="muted small">No terms for this pair.</span>';
  return `<div class="review-terms">${entries.map(([en, vi]) =>
    `<div class="review-term"><div class="small muted">${esc(en)}</div><b>${esc(vi)}</b></div>`
  ).join('')}</div>`;
}

function renderFieldErrors(submitError, fieldErrors) {
  if (!submitError && !fieldErrors.length) return '';
  return `<div class="review-errors" role="alert">
    ${submitError ? `<b>${esc(submitError)}</b>` : ''}
    ${fieldErrors.length ? `<ul>${fieldErrors.map((err) => {
      const details = Array.isArray(err.details) ? err.details.join(', ') : String(err.details || '');
      const prefix = [err.field, err.rule].filter(Boolean).join(' · ');
      return `<li>${prefix ? `<b>${esc(prefix)}</b>: ` : ''}${esc(details)}${err.severity ? ` (${esc(err.severity)})` : ''}</li>`;
    }).join('')}</ul>` : ''}
  </div>`;
}

SCREENS.qa_validation = {
  title: 'Translation review',
  panes: true,
  unmount() {
    reviews.revision++;
    reviews.currentId = '';
    reviews.current = null;
    reviews.pending = '';
  },
  parent: ['queue', 'Queue'],
  mount(page) {
    const params = new URLSearchParams(location.hash.split('?')[1] || '');
    const urlId = params.get('id');
    if (urlId && urlId !== reviews.currentId) {
      reviews.loadReview(urlId);
    } else if (!urlId) {
      go('queue');
    }
    const img = page.querySelector('img[data-review-img]');
    if (img) {
      const reviewId = img.dataset.reviewImg;
      const markFailed = () => {
        if (!reviews.imageFailed[reviewId]) {
          reviews.imageFailed[reviewId] = true;
          render();
        }
      };
      img.addEventListener('error', markFailed);
      if (img.complete && img.naturalWidth === 0) markFailed();
    }
  },
  render() {
    if (reviews.disabledMessage) {
      return pane('Translation review', head('Translation review') + renderDisabledNotice());
    }
    if (reviews.pending && !reviews.current) {
      return pane('Translation review', head('Translation review') + `<p role="status" class="muted">${esc(reviews.pending)}...</p>`);
    }
    if (reviews.error && !reviews.current) {
      return pane('Translation review', head('Translation review') + `<div class="card card-b"><p role="alert" class="msg">${esc(reviews.error)}</p><button class="btn" data-act="qa_retry">Retry</button></div>`);
    }
    const review = reviews.current;
    if (!review) {
      return pane('Translation review', head('Translation review') + emptyState('No translations to review'));
    }

    if (review.label) {
      const original = review.evidence.pair;
      const edited = review.edited_pair;
      return pane('Translation review', head(`<span title="${esc(original.pair_id)}">${esc(compactId(original.pair_id))}</span>`, `Review complete${review.display_id ? ` · ${esc(review.display_id)}` : ''}`) +
        card('Decision', `${status(review.label.toUpperCase())} ${esc(review.reviewer)} · ${esc(formatIsoTime(review.labeled_at))}
          <p>${esc(review.note || '')}</p>`) +
        card('Translation', table(['Version', 'Question', 'Answer'], `
          <tr><td>English</td><td>${esc(original.question_english)}</td><td>${esc(original.answer_english)}</td></tr>
          <tr><td>Original</td><td>${esc(original.question_vietnamese)}</td><td>${esc(original.answer_vietnamese)}</td></tr>
          ${edited ? `<tr><td>Edited</td><td>${esc(edited.question_vietnamese)}</td><td>${esc(edited.answer_vietnamese)}</td></tr>` : ''}`)) +
        `<div class="grid g2">${card('Rule flags', renderRuleFlags(original))}${card('Judge votes', renderReviewJudges(original))}</div>`);
    }
    const pair = review.evidence.pair;
    const previousPair = review.evidence.previous_pair;
    const terms = review.evidence.terms;
    const draft = reviews.draftFor(review);
    const pairId = review.target_ids?.[0] || pair.pair_id || review.review_id;
    const blocking = hasBlockingFlags(review);
    const qChanged = draft.qVi.trim() !== pair.question_vietnamese;
    const aChanged = draft.aVi.trim() !== pair.answer_vietnamese;
    const anyChanged = qChanged || aChanged;
    const editValid = anyChanged && draft.qVi.trim().length > 0 && draft.aVi.trim().length > 0;
    const imgUrl = `${SERVER}${API}/validation/reviews/${encodeURIComponent(review.review_id)}/image`;
    const imgFailed = !!reviews.imageFailed[review.review_id];
    const errorsFor = field => renderFieldErrors('', reviews.fieldErrors.filter(error => error.field === field));
    const labels = Object.entries(pair.labels || {});
    const queueIdx = reviews.items.findIndex((item) => item.review_id === review.review_id);
    const hasPrev = queueIdx > 0;
    const hasNext = queueIdx >= 0 ? queueIdx + 1 < reviews.items.length : reviews.items.length > 0;
    const posText = queueIdx >= 0 ? `${queueIdx + 1} / ${reviews.items.length}` : '';
    const nav = `<span class="row tight">
      <button class="btn sm steady" data-act="qa_prev" ${hasPrev && !reviews.submitting ? '' : 'disabled'}><i class="ph ph-caret-left"></i>Previous<span class="kbd">P</span></button>
      ${posText ? `<span class="small muted" style="min-width:44px;text-align:center"><b>${esc(posText)}</b></span>` : ''}
      <button class="btn sm steady" data-act="qa_next" ${hasNext && !reviews.submitting ? '' : 'disabled'}>Next<span class="kbd">N</span><i class="ph ph-caret-right"></i></button>
    </span>`;

    const mainBody = `
      ${head(`<span title="${esc(pairId)}">${esc(compactId(pairId))}</span>`, `<span class="row tight">${kind(review.kind)}${prio(review.priority)}</span>${review.display_id ? ` <span class="muted small">${esc(review.display_id)}</span>` : ''}`, nav)}
      ${renderFieldErrors(reviews.submitError, reviews.fieldErrors)}
      ${card('QA pair', `${table(['Field', 'English', 'Vietnamese'], `
        <tr>
          <td>Question</td>
          <td lang="en">${esc(pair.question_english || '(empty)')}</td>
          <td lang="vi">${draft.edit
            ? `<textarea class="input ${qChanged ? 'changed' : ''}" rows="3" data-input="qa_q_vi" data-live aria-label="Edit Vietnamese question">${esc(draft.qVi)}</textarea>${errorsFor('question')}`
            : esc(pair.question_vietnamese || '(empty)')}</td>
        </tr>
        <tr class="answer">
          <td>Answer</td>
          <td lang="en">${esc(pair.answer_english || '(empty)')}</td>
          <td lang="vi">${draft.edit
            ? `<textarea class="input ${aChanged ? 'changed' : ''}" rows="4" data-input="qa_a_vi" data-live aria-label="Edit Vietnamese answer">${esc(draft.aVi)}</textarea>${errorsFor('answer')}`
            : esc(pair.answer_vietnamese || '(empty)')}</td>
        </tr>`, { cls: 'fixed pair' })}`,
        draft.edit ? `<span class="small muted">${anyChanged ? 'Edited' : 'Unchanged'}</span>` : '', false)}
      <div class="grid g2">
        ${card('Rule flags', renderRuleFlags(pair))}
        ${card('Judge votes', renderReviewJudges(pair))}
      </div>
      ${renderRepairComparison(pair, previousPair)}
      ${card('Reviewer decision', `
        <div class="grid g2" style="gap:12px">
          <label class="field">Reviewer ID
            <input class="input" data-input="qa_reviewer" value="${esc(reviews.reviewer)}" placeholder="Enter reviewer ID" aria-label="Reviewer ID" ${reviews.submitting ? 'disabled' : ''}>
          </label>
          <label class="field">Note
            <textarea class="input" rows="2" data-input="qa_note" placeholder="Optional note (required for reject)" aria-label="Review note" ${reviews.submitting ? 'disabled' : ''}>${esc(draft.note)}</textarea>
          </label>
        </div>
      `)}
      <div class="decide">
        <span class="muted small">${draft.edit
          ? (editValid ? 'Changes ready to save' : !anyChanged ? 'Change at least one Vietnamese field' : 'Both Vietnamese fields are required')
          : blocking ? 'Blocking rule flags prevent accepting without edits' : ''}</span>
        <span class="spacer"></span>
        ${draft.edit
          ? `<button class="btn" data-act="qa_cancel" ${reviews.submitting ? 'disabled' : ''}>Cancel<span class="kbd">Esc</span></button>
             <button class="btn primary" data-act="qa_save_edit" ${editValid && !reviews.submitting ? '' : 'disabled'}><i class="ph ph-floppy-disk"></i>Save edit</button>`
          : `<button class="btn primary" data-act="qa_accept" ${blocking || reviews.submitting ? 'disabled' : ''} title="${blocking ? 'Disabled due to blocking rule flags' : 'Accept translation'}"><i class="ph ph-check"></i>Accept<span class="kbd">A</span></button>
             <button class="btn" data-act="qa_edit" ${reviews.submitting ? 'disabled' : ''}><i class="ph ph-pencil-simple"></i>Edit<span class="kbd">E</span></button>
             <button class="btn danger" data-act="qa_reject" ${reviews.submitting ? 'disabled' : ''}><i class="ph ph-x"></i>Reject<span class="kbd">R</span></button>`}
      </div>`;

    const sideBody = `<div class="statistics">
      <section>
        <h3>Evidence image</h3>
        <div class="pic" style="min-height:240px">${imgFailed
          ? '<span class="muted" style="text-align:center"><i class="ph ph-image-broken" style="font-size:28px"></i><br>Image unavailable</span>'
          : `<button class="review-img-btn" data-act="qa_zoom" data-src="${esc(imgUrl)}" data-label="${esc(pairId)}" title="Click to enlarge"><img class="review-img" src="${esc(imgUrl)}" alt="Evidence image for ${esc(pairId)}" data-review-img="${esc(review.review_id)}"></button>`}</div>
      </section>
      <section>
        <h3>Terms</h3>
        ${renderTerms(terms)}
      </section>
      <section>
        <h3>Labels</h3>
        ${labels.length
          ? `<dl class="kv" style="grid-template-columns:92px minmax(0, 1fr)">${labels.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}</dl>`
          : '<span class="muted small">No labels.</span>'}
      </section>
      <section>
        <details>
          <summary>IDs &amp; metadata</summary>
          <dl class="kv" style="grid-template-columns:92px minmax(0, 1fr)">
            <dt>Run ID</dt><dd><a href="#/dashboard?run=${encodeURIComponent(review.run_id)}">${esc(review.run_id)}</a></dd>
            ${review.display_id ? `<dt>Review</dt><dd>${esc(review.display_id)}</dd>` : ''}
            <dt>Pair ID</dt><dd>${idText(pairId, 'pair ID')}</dd>
            <dt>Review ID</dt><dd>${idText(review.review_id, 'review ID')}</dd>
            <dt>Batch ID</dt><dd>${idText(pair.batch_id, 'batch ID')}</dd>
            <dt>Attempt</dt><dd>${pair.attempt}</dd>
            ${pair.image_id ? `<dt>Image ID</dt><dd>${esc(pair.image_id)}</dd>` : ''}
            ${pair.status ? `<dt>Pair status</dt><dd>${status(String(pair.status).toUpperCase())}</dd>` : ''}
            <dt>Created</dt><dd>${esc(formatIsoTime(review.created_at))}</dd>
          </dl>
        </details>
      </section>
    </div>`;

    return pane('Translation review', mainBody) + pane('Evidence', sideBody, '', 'p-side');
  }
};

// ================= Relabel: form generated from LABEL_SCHEMA =================
const rlItem = () => RELABEL.find((r) => r.id === relabelState().sel) || RELABEL[0];
function rlDraft(item) { return (relabelState().draft[item.id] ||= { ...item.current }); }
function fieldOptions(f, draft) { return f.dependsOn ? f.optionsBy[draft[f.dependsOn]] || [] : f.options; }
function rlErrors(draft) {
  const errs = {};
  LABEL_SCHEMA.fields.forEach((f) => {
    if (f.type !== 'enum') return;
    const v = draft[f.key];
    if (f.required && !v) errs[f.key] = 'Required';
    else if (v && !fieldOptions(f, draft).includes(v)) errs[f.key] = `Not valid for ${f.dependsOn} = ${draft[f.dependsOn]}`;
  });
  return errs;
}
function rlChanges(item, draft) {
  return LABEL_SCHEMA.fields.filter((f) => f.type === 'enum' && (draft[f.key] || '') !== (item.current[f.key] || ''))
    .map((f) => [f.key, item.current[f.key] || '', draft[f.key] || '']);
}
function rlNextPending() {
  const st = relabelState(), next = RELABEL.find((r) => !st.status[r.id]);
  if (next) st.sel = next.id;
}
function rlSettleQueue(id, verdict) {
  const q = QUEUE.find((x) => x.id === id && x.kind === 'label_conflict');
  return q && settle(q, verdict, null);
}
ACTIONS.rl_sel = (el) => { relabelState().sel = el.dataset.id; };
ACTIONS.rl_field = (el) => {
  const item = rlItem(), draft = rlDraft(item);
  draft[el.dataset.key] = el.value;
  // A disease that does not exist for the new crop is cleared, not kept silently.
  LABEL_SCHEMA.fields.filter((f) => f.dependsOn === el.dataset.key).forEach((f) => {
    if (!fieldOptions(f, draft).includes(draft[f.key])) draft[f.key] = '';
  });
};
ACTIONS.rl_suggest = () => {
  const item = rlItem(), draft = rlDraft(item);
  Object.entries(item.suggest).forEach(([k, v]) => { if (k !== 'note') draft[k] = v; });
  relabelState().reason[item.id] ||= `Suggestion: ${item.suggest.note}`;
};
ACTIONS.rl_reset = () => { const item = rlItem(), st = relabelState(); st.draft[item.id] = { ...item.current }; st.reason[item.id] = ''; };
ACTIONS.rl_reason = (el) => { relabelState().reason[rlItem().id] = el.value; };
ACTIONS.rl_save = () => {
  const item = rlItem(), st = relabelState(), draft = rlDraft(item);
  const changes = rlChanges(item, draft), before = { ...item.current };
  const entry = { id: item.id, t: now(), who: REVIEWER, changes, reason: st.reason[item.id].trim(), schema: LABEL_SCHEMA.version };
  item.current = { ...draft };
  st.audit.unshift(entry);
  st.status[item.id] = 'RELABELED';
  st.reason[item.id] = '';
  const unsettle = rlSettleQueue(item.id, 'RELABELED');
  const labels = (k) => changes.map((c) => `${c[0]}: ${c[k] || '(empty)'}`).join(', ');
  change({ did: 'relabelled', on: item.id, from: labels(1), to: labels(2), why: entry.reason }, `${item.id}: ${changes.length} label change(s) saved`, () => {
    unsettle?.(); item.current = before; st.draft[item.id] = { ...before }; st.audit.splice(st.audit.indexOf(entry), 1); delete st.status[item.id]; st.sel = item.id;
  });
  rlNextPending();
};
ACTIONS.rl_reject = () => {
  const item = rlItem(), st = relabelState();
  const entry = { id: item.id, t: now(), who: REVIEWER, changes: [], reason: st.reason[item.id].trim(), schema: LABEL_SCHEMA.version, rejected: true };
  st.audit.unshift(entry);
  st.status[item.id] = 'REJECTED';
  const unsettle = rlSettleQueue(item.id, 'REJECTED');
  change({ did: 'dropped', on: item.id, from: 'In the batch', to: 'REJECTED', why: entry.reason }, `${item.id}: dropped from batch`, () => { unsettle?.(); st.audit.splice(st.audit.indexOf(entry), 1); delete st.status[item.id]; st.sel = item.id; });
  rlNextPending();
};

SCREENS.relabel = {
  title: 'Relabel',
  render() {
    if (!RELABEL.length) return head('Relabel') + emptyState('No labels to review');
    const st = relabelState(), item = rlItem(), draft = rlDraft(item);
    const errs = rlErrors(draft), changes = rlChanges(item, draft);
    const reason = st.reason[item.id] || '';
    const done = st.status[item.id];
    const canSave = !done && changes.length && !Object.keys(errs).length && reason.trim();
    const trail = st.audit.filter((a) => a.id === item.id);
    const status = done ? 'Done' : !changes.length ? 'No changes' : Object.keys(errs).length ? 'Correct the fields in red' : !reason.trim() ? 'Write a reason' : 'Ready';
    const field = (f) => {
      if (f.type === 'readonly') return `<div class="field"><span class="row" style="gap:4px"><i class="ph ph-lock-simple"></i>${esc(f.label)}</span><div class="input" style="display:flex;align-items:center;background:var(--surface-2);color:var(--muted)">${esc(draft[f.key])}</div><span class="hint">Read-only</span></div>`;
      const was = item.current[f.key] || '', val = draft[f.key] || '', options = fieldOptions(f, draft);
      const list = f.required ? (val ? options : ['', ...options]) : options;
      return `<label class="field"><span>${esc(f.label)}${f.required ? ' <span class="req">*</span>' : ''}</span>
        <select class="input ${was !== val ? 'changed' : ''}" data-change="rl_field" data-key="${f.key}" ${done ? 'disabled' : ''} aria-invalid="${!!errs[f.key]}">${list.map((o) => opt(o, val, o || (f.required ? 'Select a value' : '(empty)'))).join('')}</select>
        ${errs[f.key] ? `<span class="small" style="color:var(--bad)"><i class="ph ph-warning-circle"></i> ${esc(errs[f.key])}</span>` : was !== val ? `<span class="small" style="color:var(--warn)">was: ${esc(was || '(empty)')}</span>` : `<span class="hint">${esc(f.help || '')}</span>`}</label>`;
    };
    return `
      ${head('Relabel', `Label schema ${LABEL_SCHEMA.version}, ${LABEL_SCHEMA.glossary}`)}
      <div class="cols">
        <div class="narrow">
          ${card(`${relabelPending()} pending`, `<div class="steps">${RELABEL.map((r) => `<button class="step" data-act="rl_sel" data-id="${esc(r.id)}" aria-expanded="${r.id === item.id}"><i class="ph ph-image" style="color:var(--faint)"></i><span style="flex:1"><b style="font-weight:500">${esc(r.id)}</b><div class="small muted">${esc(r.why.replaceAll('_', ' '))}</div></span>${tag(st.status[r.id] || 'PENDING', false)}</button>`).join('')}</div>`, '', false)}
          ${card('Schema', table(['Field', 'Type', ['Values', 'num']], LABEL_SCHEMA.fields.map((f) => `<tr><td>${f.key}${f.required ? ' <span class="req">*</span>' : ''}</td><td class="muted">${f.type}</td><td class="num">${f.type === 'readonly' ? 'None' : `<b>${fieldOptions(f, draft).filter(Boolean).length}</b>`}</td></tr>`).join('')), `<span class="pill">${LABEL_SCHEMA.version}</span>`, false)}
        </div>
        <div class="wide">
          <div class="row">${ref(item.id)}${kind(item.why)}<span class="muted">${esc(item.from)}</span><span class="spacer"></span>${done ? tag(done) : ''}</div>
          <div class="grid g2">
            ${card('Image', `<div class="pic" style="height:220px">${leaf(190, { alt: item.id, spots: item.current.disease !== 'healthy' || item.why !== 'label_conflict' })}</div>`)}
            ${card('Sources', `${table(['Source', 'Label'], item.sources.map(([s, l]) => `<tr><td>${esc(s)}</td><td><b>${esc(l)}</b></td></tr>`).join(''))}
              ${item.suggest ? `<div class="card-b" style="border-top:1px solid var(--line);background:var(--surface-2)"><div class="row"><i class="ph ph-lightbulb" style="color:var(--muted)"></i><b>Suggested</b><span>${Object.entries(item.suggest).filter(([k]) => k !== 'note').map(([k, v]) => `${k} = <b>${esc(v)}</b>`).join(', ')}</span></div><div class="small muted" style="margin:4px 0 8px">${esc(item.suggest.note)}</div><button class="btn sm" data-act="rl_suggest" ${done ? 'disabled' : ''}><i class="ph ph-magic-wand"></i>Apply</button></div>` : '<div class="card-b small muted" style="border-top:1px solid var(--line)">No suggestion</div>'}`, '', false)}
          </div>
          ${card('Labels', `<div class="grid g2" style="gap:14px">${LABEL_SCHEMA.fields.map(field).join('')}</div>
            <label class="field" style="margin-top:14px">Reason (required)<textarea class="input" rows="2" data-input="rl_reason" data-live placeholder="Example: ringed lesions" ${done ? 'disabled' : ''}>${esc(reason)}</textarea></label>`,
            `<span class="small muted">${changes.length} changed</span>`)}
          ${card('Changes', changes.length ? `<div style="display:flex;flex-direction:column;gap:6px">${changes.map(([k, a, b]) => `<div class="diff"><b style="width:130px">${k}</b><span class="del">${esc(a || '(empty)')}</span><i class="ph ph-arrow-right"></i><span class="add">${esc(b || '(empty)')}</span></div>`).join('')}</div>` : '<span class="muted">No changes</span>')}
          ${card('History', trail.length ? `<div class="timeline">${trail.map((a) => `<div class="ev"><i class="ph ${a.rejected ? 'ph-trash' : 'ph-pencil-simple-line'}"></i><span>${a.t}, ${a.who}, schema ${a.schema}: ${a.rejected ? tag('REJECTED') : a.changes.map(([k, x, y]) => `${k}: from ${esc(x || '(empty)')} to <b>${esc(y || '(empty)')}</b>`).join(', ')}<div class="small muted">${esc(a.reason)}</div></span></div>`).join('')}</div>` : '<span class="muted small">No changes</span>')}
          <div class="decide"><span class="muted small">${status}</span><span class="spacer"></span>
            <button class="btn" data-act="rl_reset" ${done || (!changes.length && !reason) ? 'disabled' : ''}><i class="ph ph-arrow-counter-clockwise"></i>Reset</button>
            <button class="btn danger" data-act="rl_reject" ${done || !reason.trim() ? 'disabled' : ''} title="Reason required"><i class="ph ph-trash"></i>Drop image</button>
            <button class="btn primary" data-act="rl_save" ${canSave ? '' : 'disabled'}><i class="ph ph-floppy-disk"></i>Save</button></div>
        </div>
      </div>`;
  }
};
SCREENS.label_conflict = SCREENS.relabel;

// ================= Groups =================
ACTIONS.group_open = (el) => { S.group = el.dataset.id; go('group'); };
const groupById = (id) => GROUPS.find((g) => g.id === id);
ACTIONS.grp_split = (el) => {
  const { id, images } = groupById(S.group), i = images.findIndex((x) => x.id === el.dataset.id), img = images[i];
  images.splice(i, 1);
  change({ did: 'removed from its group', on: img.id, from: id, to: 'No group' }, `${img.id} removed from ${id}`, () => images.splice(i, 0, img));
};
function groupFacts(g) {
  const held = g.images.filter((x) => x.split === 'HELD').length;
  return { held, state: held ? 'HELD' : 'OK', sources: new Set(g.images.map((x) => x.src)).size };
}
function groupRow(g) {
  const { held, state, sources } = groupFacts(g);
  return `<tr data-act="group_open" data-id="${g.id}">
    <td><button class="linkbtn" data-act="group_open" data-id="${g.id}">${g.id}</button></td><td>${status(state)}</td><td>${g.split}</td>
    <td class="num"><b>${g.images.length}</b></td><td class="num"><b>${held}</b></td><td class="num"><b>${sources}</b></td></tr>`;
}
SCREENS.group = {
  title: 'Groups',
  opened: () => groupById(S.group)?.id,
  close() { S.group = null; },
  render() {
    const g = groupById(S.group);
    if (!g) return `${head('Groups')}
      ${table(['Group', 'State', 'Split', ['Images', 'num'], ['Held', 'num'], ['Sources', 'num']], GROUPS.map(groupRow).join(''), { empty: 'No groups yet' })}`;
    const { held, state, sources } = groupFacts(g);
    return `
      ${backTo('Groups')}
      ${head(g.id, `Linked by ${g.method}`)}
      ${hero(status(state), `<span class="res figs"><span><b>${g.images.length}</b> images</span><span><b>${held}</b> held</span><span><b>${sources}</b> sources</span><span><b>${g.split}</b> split</span></span>`, '')}
      <div class="sqs">${g.images.map((x, i) => `
        <section class="sq"><span class="sq-t">${esc(x.id)}</span><span class="sq-b"><span class="sq-pic">${leaf(120, { rotate: i * 9 - 12, alt: x.id })}</span><span class="muted">${esc(x.src)}, ${esc(x.how)}</span></span>
          <span class="sq-f"><span>${x.split}</span><span class="spacer"></span><button class="linkbtn" data-act="grp_split" data-id="${x.id}">Remove</button></span></section>`).join('')}</div>`;
  }
};

// ================= Blind audit =================
function auditDecide(v) {
  const a = auditState(), pair = AUDIT[a.i];
  if (!pair) return;
  a.res[pair.id] = { v, note: a.note.trim() };
  a.note = '';
  const next = AUDIT.findIndex((p) => !a.res[p.id]);
  a.i = next < 0 ? AUDIT.length : next;
  change({ did: 'graded', on: pair.id, from: 'Not graded', to: v, why: a.res[pair.id].note, sealed: true }, `${pair.id}: ${v}`, () => { delete a.res[pair.id]; a.i = AUDIT.indexOf(pair); });
}
ACTIONS.au = (el) => auditDecide(el.dataset.v);
ACTIONS.au_note = (el) => { auditState().note = el.value; };
ACTIONS.au_restart = () => { S.audit = { i: 0, res: {}, note: '' }; record({ did: 'restarted', on: 'blind audit', from: 'Graded', to: 'Not graded' }); };
KEYS.audit = { 1: () => auditDecide('CORRECT'), 2: () => auditDecide('WRONG') };

SCREENS.audit = {
  title: 'Blind audit',
  render() {
    if (!AUDIT.length) return head('Blind audit') + emptyState('No image pairs to audit');
    const a = auditState(), pair = AUDIT[a.i], done = Object.keys(a.res).length;
    const missed = Object.values(a.res).filter((r) => r.v === 'WRONG').length;
    const [lo, hi] = wilson(missed, done);
    const progress = `<div class="row" style="flex-wrap:nowrap"><span class="meter" style="flex:1"><span style="width:${(done / AUDIT.length) * 100}%;background:var(--ink-2)"></span></span><span class="small">${done} / ${AUDIT.length}</span></div>`;
    const summary = card('Gate 7.8', `<dl class="kv" style="grid-template-columns:100px 1fr"><dt>Audited</dt><dd>${done}</dd><dt>Missed</dt><dd>${missed}</dd>
      <dt>Miss rate</dt><dd>${done ? `<b>${pct(missed, done)}</b>, 95% interval ${pct(lo, 1)} to ${pct(hi, 1)}` : 'No data'}</dd></dl>`);
    if (!pair) return `${head('Blind audit done', `${AUDIT.length} sample pairs`, '<button class="btn" data-act="au_restart"><i class="ph ph-arrow-counter-clockwise"></i>Restart</button>')}${progress}${summary}`;
    return `
      ${head('Blind audit', 'Same leaf?', '<span class="pill"><i class="ph ph-eye-slash"></i>Model score hidden</span>')}
      ${progress}
      ${card(pair.id, `<div class="grid g2">
        <div class="pic" style="height:280px">${leaf(230, { alt: 'Image A' })}</div>
        <div class="pic" style="height:280px">${leaf(230, { rotate: pair.rot, alt: 'Image B' })}</div></div>
        <label class="field" style="margin-top:12px">Note<input class="input" value="${esc(a.note)}" data-input="au_note" placeholder="optional"></label>`)}
      <div class="decide"><span class="muted small">Correct: the images show the same leaf</span><span class="spacer"></span>
        <button class="btn primary" data-act="au" data-v="CORRECT"><i class="ph ph-check"></i>Correct<span class="kbd">1</span></button>
        <button class="btn" data-act="au" data-v="WRONG"><i class="ph ph-x"></i>Wrong<span class="kbd">2</span></button></div>
      ${summary}`;
  }
};
