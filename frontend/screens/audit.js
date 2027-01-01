// ================= Blind audit: grade sampled translations without seeing pair IDs =================

class AuditStore {
  batches = [];
  currentRunId = '';
  assignment = null;
  sessionName = '';
  typedName = reviews.reviewer;
  selected = null;
  note = '';
  skipped = [];
  listPending = '';
  listError = '';
  listRevision = 0;
  pairPending = '';
  pairError = '';
  pairRevision = 0;
  disabledMessage = '';
  submitError = '';
  submitConflict = false;
  submitting = false;
  imageItemId = '';
  imageLoaded = false;
  imageFailed = false;

  showLoadError(error, target) {
    if (error.status === 503) this.disabledMessage = error.message;
    else if (target === 'list') this.listError = error instanceof TypeError ? `Cannot connect to the audit API at ${SERVER}.` : error.message;
    else this.pairError = error instanceof TypeError ? `Cannot connect to the audit API at ${SERVER}.` : error.message;
  }

  async loadBatches() {
    const rev = ++this.listRevision;
    this.listPending = 'Loading batches';
    this.listError = '';
    this.disabledMessage = '';
    render();
    try {
      const data = await reviews.request('/audits');
      if (rev !== this.listRevision) return;
      this.batches = Array.isArray(data) ? data : [];
    } catch (err) {
      if (rev === this.listRevision) this.showLoadError(err, 'list');
    } finally {
      if (rev === this.listRevision) {
        this.listPending = '';
        render();
      }
    }
  }

  async loadNext() {
    if (!this.currentRunId || !this.sessionName) return;
    const rev = ++this.pairRevision;
    this.pairPending = 'Loading the next pair';
    this.pairError = '';
    this.submitError = '';
    this.submitConflict = false;
    this.assignment = null;
    this.selected = null;
    this.note = '';
    this.imageItemId = '';
    this.imageLoaded = false;
    this.imageFailed = false;
    render();
    try {
      const params = new URLSearchParams({ grader: this.sessionName });
      this.skipped.forEach((id) => params.append('skip', id));
      const data = await reviews.request(`/audits/${encodeURIComponent(this.currentRunId)}/next?${params}`);
      if (rev !== this.pairRevision) return;
      this.assignment = data;
    } catch (err) {
      if (rev === this.pairRevision) this.showLoadError(err, 'pair');
    } finally {
      if (rev === this.pairRevision) {
        this.pairPending = '';
        render();
      }
    }
  }

  openBatch(runId) {
    if (this.currentRunId === runId) { this.resume(); return; }
    this.currentRunId = runId;
    this.skipped = [];
    this.assignment = null;
    this.selected = null;
    this.note = '';
    this.pairError = '';
    this.submitError = '';
    this.imageItemId = '';
    if (this.sessionName) this.loadNext();
  }

  // Leaving the screen cancels a load, and other graders can finish pairs in the meantime.
  resume() {
    if (!this.assignment?.item && !this.pairPending) this.loadNext();
  }

  startSession() {
    const name = this.typedName.trim();
    if (!name) return;
    this.sessionName = name;
    reviews.reviewer = name;
    saveReviewer(name);
    this.loadNext();
  }

  changeName() {
    this.sessionName = '';
    this.assignment = null;
    this.typedName = reviews.reviewer;
  }

  skipCurrent() {
    if (!this.assignment?.item) return;
    this.skipped.push(this.assignment.item.item_id);
    this.loadNext();
  }

  async saveGrade() {
    const item = this.assignment?.item;
    if (!item || this.selected === null || this.submitting || this.pairPending || !this.imageLoaded) return;
    const itemId = item.item_id;
    const runId = this.currentRunId;
    this.submitting = true;
    this.submitError = '';
    this.submitConflict = false;
    render();
    try {
      const progress = await reviews.request(`/audits/items/${encodeURIComponent(itemId)}/grade`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          grader: this.sessionName,
          has_error: this.selected,
          note: this.note.trim() || null
        })
      });
      // Update the count of this batch in the left pane from the response.
      const batch = this.batches.find((b) => b.run_id === runId);
      if (batch) batch.progress = progress;
      // The last grade closes the sample, so the batch leaves the list.
      if (progress.graded === progress.total) this.loadBatches();
      // A batch or name change during the request must not clear the pair now on screen.
      if (this.currentRunId !== runId || this.assignment?.item?.item_id !== itemId) return;
      await this.loadNext();
    } catch (err) {
      if (this.currentRunId !== runId || this.assignment?.item?.item_id !== itemId) return;
      this.submitError = err.message;
      this.submitConflict = err.status === 409;
    } finally {
      this.submitting = false;
      render();
    }
  }

  markImageLoaded(itemId) {
    if (this.imageItemId !== itemId) return;
    if (!this.imageLoaded) {
      this.imageLoaded = true;
      render();
    }
  }

  markImageFailed(itemId) {
    if (this.imageItemId !== itemId) return;
    if (!this.imageFailed) {
      this.imageFailed = true;
      this.imageLoaded = false;
      render();
    }
  }
}

const audits = new AuditStore();

ACTIONS.au_batch = (el) => { audits.openBatch(el.dataset.id); };
ACTIONS.au_start = () => { audits.startSession(); };
ACTIONS.au_name = (el) => { audits.typedName = el.value; };
ACTIONS.au_change_name = () => { audits.changeName(); };
ACTIONS.au_error = () => { audits.selected = true; };
ACTIONS.au_no_error = () => { audits.selected = false; };
ACTIONS.au_note = (el) => { audits.note = el.value; };
ACTIONS.au_save = () => { audits.saveGrade(); };
ACTIONS.au_skip = () => { audits.skipCurrent(); };
// An empty item ID makes mount start over with this image.
ACTIONS.au_image_retry = () => { audits.imageItemId = ''; audits.imageFailed = false; };
ACTIONS.au_retry = () => { audits.loadNext(); };
ACTIONS.au_load_next = () => { audits.submitError = ''; audits.submitConflict = false; audits.loadNext(); };
ACTIONS.au_refresh = () => { audits.loadBatches(); audits.resume(); };
ACTIONS.au_open_run = (el) => {
  const st = reportState();
  st.sel = el.dataset.id;
  st.reports = [];
  st.loadedRun = null;
  st.error = '';
  go('report');
};
ACTIONS.au_open_audit = (el) => {
  audits.openBatch(el.dataset.id);
  go('audit');
};

KEYS.audit = {
  1: () => { if (audits.assignment?.item) audits.selected = true; },
  2: () => { if (audits.assignment?.item) audits.selected = false; }
};

function auditBatchButton(batch) {
  const progress = batch.progress || { graded: 0, total: 0 };
  const mode = batch.mode === 'production' ? 'Production' : 'Trial run';
  return `<button class="step" data-act="au_batch" data-id="${esc(batch.run_id)}" aria-pressed="${audits.currentRunId === batch.run_id}">
    <i class="ph ph-eye-slash" style="color:var(--faint)"></i>
    <span style="flex:1"><b style="font-weight:500" title="${esc(batch.run_id)}">${esc(compactId(batch.run_id))}</b>
    <div class="small muted">${esc(mode)}, ${progress.graded} of ${progress.total} graded</div></span>
  </button>`;
}

function auditLeftPane() {
  const buttons = audits.batches.map(auditBatchButton).join('');
  const empty = 'No batches wait for an audit. Run the batch gate to start one.';
  return pane('Batches', `
    ${head('Batches', '', refreshButton('sm', 'au_refresh', !!audits.listPending))}
    ${audits.disabledMessage ? `<div class="card card-b" role="alert"><p class="muted">${esc(audits.disabledMessage)}</p></div>` : ''}
    ${audits.listError ? `<p role="alert" class="msg">${esc(audits.listError)}</p>` : ''}
    ${audits.listPending ? `<p role="status" class="muted small">${esc(audits.listPending)}...</p>` : ''}
    ${buttons ? `<div class="steps">${buttons}</div>` : (!audits.listPending && !audits.disabledMessage ? `<p class="muted">${empty}</p>` : '')}
  `);
}

function auditNameForm() {
  return `<form data-submit="au_start">
    <label class="field">Your name
      <input class="input" data-input="au_name" data-live value="${esc(audits.typedName)}" placeholder="Enter your name"
        aria-label="Your name" ${audits.submitting ? 'disabled' : ''}>
    </label>
    <button class="btn primary" type="submit" ${audits.typedName.trim() ? '' : 'disabled'}>
      <i class="ph ph-play"></i>Start grading</button>
  </form>`;
}

function auditSessionLine() {
  return `<div class="row" style="margin-bottom:12px">
    <span class="muted small">Grading as <b>${esc(audits.sessionName)}</b></span>
    <span class="spacer"></span>
    <button class="btn sm" data-act="au_change_name">Change name</button>
  </div>`;
}

function auditPairView() {
  const item = audits.assignment?.item;
  if (!item) return '';
  const imgUrl = `${SERVER}${API}/audits/items/${encodeURIComponent(item.item_id)}/image`;
  const saveDisabled = audits.selected === null || audits.submitting || !!audits.pairPending || !audits.imageLoaded;
  const conflictButton = audits.submitConflict
    ? `<button class="btn" data-act="au_load_next">Load next pair</button>`
    : '';
  return `
    ${audits.imageFailed ? `
      <div class="card card-b" role="alert">
        <p>The image is not available on this machine.</p>
        <button class="btn" data-act="au_image_retry">Try again</button>
        <button class="btn" data-act="au_skip"><i class="ph ph-arrow-right"></i>Skip this pair</button>
      </div>` : `
      <div class="pic" style="min-height:240px;text-align:center">
        <img src="${esc(imgUrl)}" alt="Evidence image" style="max-width:100%;max-height:400px" data-audit-image="${esc(item.item_id)}">
      </div>`}
    ${card('English', `
      <p><b>Question</b></p><p lang="en">${esc(item.question_english)}</p>
      <p><b>Answer</b></p><p lang="en">${esc(item.answer_english)}</p>`)}
    ${card('Vietnamese', `
      <p><b>Question</b></p><p lang="vi">${esc(item.question_vietnamese)}</p>
      <p><b>Answer</b></p><p lang="vi">${esc(item.answer_vietnamese)}</p>`)}
    <p class="small muted">An error is a translation error only: a wrong meaning, number or term, an added or missing idea, leftover English, or Vietnamese that a reader cannot understand. If the English source is wrong, or the image does not match, choose No error and write a note.</p>
    <div class="row" style="gap:8px">
      <button class="btn ${audits.selected === true ? 'primary' : ''}" data-act="au_error" aria-pressed="${audits.selected === true}">
        <i class="ph ph-x"></i>Error<span class="kbd">1</span></button>
      <button class="btn ${audits.selected === false ? 'primary' : ''}" data-act="au_no_error" aria-pressed="${audits.selected === false}">
        <i class="ph ph-check"></i>No error<span class="kbd">2</span></button>
    </div>
    <label class="field" style="margin-top:12px">Note
      <textarea class="input" rows="2" data-input="au_note" placeholder="Optional note"
        aria-label="Note" ${audits.submitting ? 'disabled' : ''}>${esc(audits.note)}</textarea>
    </label>
    ${audits.submitError ? `<p role="alert" class="msg">${esc(audits.submitError)}</p>${conflictButton}` : ''}
    <div class="decide">
      <span class="muted small">You cannot change a saved grade.</span>
      <span class="spacer"></span>
      <button class="btn primary" data-act="au_save" ${saveDisabled ? 'disabled' : ''}>
        <i class="ph ph-floppy-disk"></i>Save grade</button>
    </div>`;
}

function auditEmptyState() {
  const assignment = audits.assignment;
  const waiting = assignment.waiting_for_others;
  const skippedCount = audits.skipped.length;
  const complete = assignment.progress.graded === assignment.progress.total;
  const parts = [];
  if (complete) {
    parts.push('All grades are saved. Run the batch gate again to get the result.');
  } else if (waiting > 0) {
    parts.push(`You graded every pair you can. ${waiting} ${waiting === 1 ? 'grade needs' : 'grades need'} another grader.`);
  }
  if (!complete && skippedCount > 0) {
    parts.push(`You skipped ${skippedCount} ${skippedCount === 1 ? 'pair' : 'pairs'}. Grade them on a machine that has the images.`);
  }
  const action = complete
    ? `<button class="btn" data-act="au_open_run" data-id="${esc(audits.currentRunId)}">Open Batches</button>`
    : '';
  return card('Progress', `<p>${esc(parts.join(' '))}</p>${action}`);
}

function auditRightPane() {
  if (audits.disabledMessage) {
    return pane('Grade', head('Blind audit') + `<div class="card card-b" role="alert"><p class="muted">${esc(audits.disabledMessage)}</p></div>`);
  }
  if (!audits.sessionName) {
    return pane('Grade', head('Blind audit') + card('Your name', auditNameForm()));
  }
  if (audits.pairPending && !audits.assignment) {
    return pane('Grade', head('Blind audit') + auditSessionLine() + `<p role="status" class="muted">${esc(audits.pairPending)}...</p>`);
  }
  if (audits.pairError && !audits.assignment) {
    return pane('Grade', head('Blind audit') + auditSessionLine() + `<div class="card card-b"><p role="alert" class="msg">${esc(audits.pairError)}</p><button class="btn" data-act="au_retry">Retry</button></div>`);
  }
  const assignment = audits.assignment;
  if (!assignment) {
    return pane('Grade', head('Blind audit') + auditSessionLine() + '<p class="muted">Select a batch to grade.</p>');
  }
  if (!assignment.item) {
    return pane('Grade', head('Blind audit') + auditSessionLine() + auditEmptyState());
  }
  const progress = assignment.progress;
  return pane('Grade', `
    ${head('Blind audit', `${progress.graded} of ${progress.total} graded`)}
    ${auditSessionLine()}
    ${auditPairView()}`);
}

SCREENS.audit = {
  title: 'Blind audit',
  panes: true,
  unmount() {
    audits.listRevision++;
    audits.pairRevision++;
    audits.listPending = '';
    audits.pairPending = '';
  },
  mount(page, first) {
    if (first) {
      // The Review screen can set the name after this file loads.
      if (!audits.sessionName) audits.typedName = reviews.reviewer;
      audits.loadBatches();
      audits.resume();
    }
    // Attach image listeners here, not inline, so a redraw does not reload the image.
    const img = page.querySelector('img[data-audit-image]');
    if (img) {
      const itemId = img.dataset.auditImage;
      if (audits.imageItemId !== itemId) {
        audits.imageItemId = itemId;
        audits.imageLoaded = false;
        audits.imageFailed = false;
      }
      img.addEventListener('load', () => audits.markImageLoaded(itemId));
      img.addEventListener('error', () => audits.markImageFailed(itemId));
      if (img.complete) {
        if (img.naturalWidth > 0) audits.markImageLoaded(itemId);
        else audits.markImageFailed(itemId);
      }
    }
  },
  render() {
    return auditLeftPane() + auditRightPane();
  }
};
