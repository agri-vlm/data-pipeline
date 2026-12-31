# Progress

### 2026-12-31 12:55 UTC+07:00 — Standardize system IDs and review display keys (#53)

| Commit | Change |
|---|---|
| `c6cf44c` feat(ids): standardize system ids on uuidv7 and review display_id | Added RFC 9562 `generate_uuid7()`, wired system-generated IDs (`review_id`, `silver_run_id`, `Source.run_id`, `gate_run_id`, default `run_id`), and added PostgreSQL `seq` + `REV-0001` `display_id` on `ReviewItem`. |
| `45321f9` feat(console): render compact ids, display keys and copy actions | Rendered `REV-` display keys, head+tail `compactId`, and one-click copy buttons across Queue, Review, Batches, Sources and Silver tables; moved default `run_id` generation to the server. |
| `c68f5af` test(ids): cover uuidv7 generator, review seq migration and console copy | Added unit, PostgreSQL migration, Runs API and Playwright clipboard tests. |
| `6b3a608` docs(ids): document uuidv7 ids and review display keys | Documented `display_id`, `gate_<uuid7>` and automatic `run_<uuid7>` formats. |

Check: `uv run pre-commit run --all-files`, `node --check`, and 565/565 pytest tests (including PostgreSQL and Playwright Chromium, 0 skipped) passed; independent review found 0 blocking issues.

### 2026-12-31 12:54 UTC+07:00 — System requirements (FR/NFR) and architecture docs alignment

| Commit | Change |
|---|---|
| `ee7cdb1` docs: add functional and non-functional requirements | Added `docs/architecture/requirements.md` with 40 FRs and 22 NFRs linked from `docs/README.md` and `README.md`. |
| `8358ba8` docs: align stage pages with implemented pipeline | Synchronized stage architecture docs and `hld.excalidraw.svg` with recent PRs (#47, #49, #50, #52, #54) and Miro LLD v10. |
| `9a3d126` docs: update local development guide for review panes and batch gate | Documented the two-pane review workflow, batch gate procedure, 503/415 routes and localhost Docker binding. |
| `18b367b` docs: apply review precision fixes to requirements and local guide | Tightened pane naming, run artifact paths, NOT RUN conditions and Docker binding status from independent review. |

Check: `uv run pre-commit run --all-files` passed, 133/133 links and anchors resolved, and independent review found 0 blocking issues.

### 2026-12-31 12:14 UTC+07:00 — Translation review two-pane layout and navigation

| Commit | Change |
|---|---|
| `d606cd3` feat(console): move translation review to two-pane layout | The Translation review screen uses a focused main pane and an independent Evidence side pane with enlarged zoomable images, aligned badges, non-wrapping Previous/Next controls and reload queue recovery. |
| `c234def` test(validation): cover review panes, navigation and reload | Chromium E2E tests verify the Evidence side pane, Previous/Next bounds and direct URL reload counter recovery. |

Check: `uv run pre-commit run --all-files`, `node --check`, and 22 Playwright E2E tests (`test_reviews.py` with PostgreSQL and `test_console_e2e.py`) passed.

### 2026-12-31 12:03 UTC+07:00 — Run review contracts and service interfaces

| Commit | Change |
|---|---|
| `097ae08` test(runs): pin run review and gate contracts | Tests pin HTTP errors, readiness, persistence, resume and gate behavior. |
| `20e5a8b` refactor(runs): simplify run and review interfaces | Services own run reads and review count overlays without changing HTTP behavior. |

Check: `uv run pre-commit run --all-files` passed. 555 backend tests passed with PostgreSQL and Chromium. Zero tests skipped. OpenAPI remained byte-identical.

### 2026-12-31 10:05 UTC+07:00 — Deterministic batch gate and batch report (#38)

| Commit | Change |
|---|---|
| `27b7d0e` feat(validation): add deterministic batch gate and report storage | The gate runs the four deterministic checks under the run lock and saves one atomic report per gate run. |
| `c763c66` feat(console): connect batches screen to batch gate api | Operators run the batch gate and inspect findings and gate history from the Batches screen. |
| `a2ea26c` test(validation): cover deterministic batch gate and console flow | Unit, API and Chromium tests verify completeness, source integrity, text tampering, merge conflicts and UI state. |
| `ff0391c` docs(validation): document deterministic batch gate and routes | Architecture and local guides record the deterministic rules, report schema and run gate endpoints. |

Check: `uv run pre-commit run --all-files`, `node --check`, 509 backend tests and 11 Chromium E2E tests passed; live console UI verified.

### 2026-12-30 12:05 UTC+07:00 — Review fixes for raw source ingestion (#48)

| Commit | Change |
|---|---|
| `3da230d` fix(pipeline): quarantine unsupported answer types in silver | One row with an answer type such as `free_form` no longer blocks the publication of the other rows. |
| `e7a03ef` fix(console): clear the raw source draft after ingestion | The form is empty after a successful ingestion. A failed ingestion keeps the name and files. |
| `7cb0e4c` fix(console): keep vietnamese input composition during redraws | A redraw waits until the person finishes a composed character. A click during composition reaches its target. |

Check: the unit, integration, PostgreSQL and Chromium tests passed.

### 2026-12-29 09:59 UTC+07:00 — Raw source ingestion and versioned label joins (#48)

| Commit | Change |
|---|---|
| `7fb64a9` feat(pipeline): preserve raw files in bronze | Bronze keeps the exact bytes of mixed files. Sources need no licence or mapping before ingestion. |
| `452e727` feat(pipeline): transform silver rows and publish curated datasets | Mapping runs after ingestion. Invalid rows go to quarantine with a reason, and only rows with confirmed rights are published. |
| `d1669c1` feat(pipeline): join independent source revisions in silver | New labels need no second upload of the questions. Each result records both revisions and both keys. |
| `24b72c7` feat(console): add raw source ingestion and bronze explorer | People ingest, explore, map and publish from the console. A redraw no longer loses the files that a person selects. |
| `227ea5c` fix(console): recover raw source navigation from stale scripts | A browser with an old cached script reloads the correct screen. |

Check: `uv run pytest` passed with Chromium and PostgreSQL.

### 2026-12-28 19:47 UTC+07:00 — Human review of pending translations (#37)

| Commit | Change |
|---|---|
| `fc6dd86` feat(validation): persist translation reviews and recover pending pairs | PostgreSQL saves the first decision and any edit. Recovery uses saved checkpoints and preserves the original verdicts. |
| `e0b7a3d` feat(console): review translations and keep run counts in sync | Reviewers can accept, edit or reject a translation. The queue and dashboard show the updated counts. |
| `88ed629` test(validation): verify review decisions, recovery and console flows | Tests cover concurrent decisions, rollback, restart, resume and the browser workflow. |
| `4965c21` docs(validation): document review setup and queue recovery | The guide explains database setup, review actions and recovery after an outage. |

### 2026-12-26 21:54 UTC+07:00 — Source window and import errors in the console

| Commit | Change |
|---|---|
| `663dbd7` feat(datasets): read pairs by page and explain a refused import | The API reads only one page of a large source. A refused import names the missing columns, or the wrong field and its pair. |
| `f481f4a` feat(console): open the pairs of a source in a window | A click on a source card shows the number, ID, text and labels of its pairs. The number in a ring chart gets smaller when it is long. |
| `b62ddf2` docs(console): describe the source window and the pairs route | The guide explains the window and the new route. |
| `750b25a` feat(console): show the first pairs on each source card | A card shows full questions with their number, crop and disease, in the same style as the window. |

### 2026-12-26 21:28 UTC+07:00 — Model status, tokens and cost in the console

| Commit | Change |
|---|---|
| `10c70b5` feat(runs): count tokens and estimate the cost of each model | The checkpoint keeps the totals across a resume. A run that stops because of the account names the reason. |
| `7d81011` feat(api): report if each configured model is available | The check asks the provider and uses no tokens. |
| `3ada0b1` fix(console): align the fields and the button of the run settings | The checkbox and the button were above the line of the fields. |
| `5c2591b` feat(console): show models, tokens and estimated costs | People see the status of each model, the cost of each run and an estimate before they start. |
| `c29fc56` docs: describe the model status and the estimated cost | The guide explains each status and where the prices come from. |

### 2026-12-26 20:38 UTC+07:00 — Run progress and sample distribution in the console

| Commit | Change |
|---|---|
| `9dc57b9` feat(runs): report the source and chunk size of each run | The console can group runs by source and show the current chunk. Older checkpoints load with both values. |
| `d70dbb6` feat(datasets): count samples per class, question type and split | The API returns pair counts per crop, disease, question type and split. |
| `9cb46d7` feat(console): show live run progress and compare batches by source | The dashboard compares batches, samples and verdicts by source. The run page shows meters, pair activity and judge votes. |
| `c555b50` feat(console): show the sample distribution of all sources | One filtered table joins all sources. Its counts replace an estimated 70/10/20 split. |
| `39c511b` style(console): write the interface text in plain sentences | The text follows ASD-STE100 and has no separator symbols. |
| `604a84d` feat(console): split the dashboard and the run page into two panes | The list and the details scroll in separate panes. |
| `f8e0abb` style(console): align the figures and always show every status | Fewer figures compete for attention, and a failed run always shows in the same place. |
| `b90fd2e` feat(api): name sources and record the start of each run | People can trace a file name and a start time, but not a hash. |
| `d965f4d` feat(console): trace sources and runs by name with ring charts | A click on a source limits the page to it. Refresh reads the sources again. |
| `5d89724` feat(console): split the run history into id, type and start columns | Each fact has its own column. Labels separate the status of a batch from the verdict of a pair. |
| `59530bc` style(console): say that the filter values come from the dataset | The form tells people where the crops and question types come from. |
| `25ec753` feat(console): show the verdicts of each run in the history | A full bar told nothing about a completed run. The bar now shows the verdicts and the pairs that are left. |
| `8db8d29` style(console): name the right pane statistics | The pane holds charts and class checks of all batches. |
| `800c1af` feat(console): show the id, crop and disease of each pair | Similar questions are easy to tell apart. |
| `9e0ba8c` feat(console): let people set the id of a run | An empty field still gives an automatic ID. |
| `8a6b6f6` feat(console): number the runs and the pairs | People read numbers. The full IDs stay in the details and tooltips. |
| `c36671e` feat(console): list the sources and show their statistics beside the selection | The right pane follows the filters, and it has the same width on all screens. |
| `f7d795e` feat(console): show the diseases in each split as bars | A bar shows a missing split faster than a sentence. |
| `4af2ceb` feat(console): explain why production is locked | The New batch page says that production needs a calibrated policy. |
| `6c23a0d` docs(console): describe sources, run ids and run history | The console guide matches the new screens. |
| `3ed593b` docs(architecture): match the api runs and validation rules | The architecture pages describe the run folders, resume rules and routes that the code uses. |
| `2f0edd7` docs: use the run folder names and add the console scope | The remaining pages used an old folder path. A pair that waits for repair blocks a batch. |
| `24235ad` feat(console): shorten the run page and call a dry run a trial run | A dry run calls paid models, so the old name misled people. IDs moved to tooltips. |
| `c3cb7f5` feat(console): list the sources on the trial run and batch pages | People see which source the statistics describe. |
| `81dc2fd` style(console): use square corners and drop the dashboard subtitle | The cards and controls match the square panes. |
| `87fe527` feat(console): show sources as cards and add a shuffle button | One click gives a new sample. The same seed always gave the same one. |
| `92d041a` feat(console): show sample questions on the source cards | People recognize a source by its content. |
| `9a4e9d4` fix(runs): let people cancel a run after a worker crash | The API reported a crashed run as failed, but refused to cancel it. |
| `6dc672d` fix(console): escape source names and correct the pair counts | A file name with HTML could run code in the console. The chips now count the pairs on screen, and a finished sample no longer follows another calibration run. |

All 396 backend tests, the Chromium test and Ruff passed. Screenshots at four widths showed no overflow.

### 2026-12-26 20:12 UTC+07:00 — Calibration and batch runs in the review console

| Commit | Change |
|---|---|
| `003bf16` feat(calibration): run and grade calibration from the review console | Reviewers can submit blind grades and reopen a run. |
| `f017e84` feat(pipeline): connect curated samples to resumable console runs | Selected groups feed calibration, dry runs and production. Production checks the locked policy and glossary. |
| `21e2b58` test(console): exercise calibration and batch runs in chromium | The browser drives the local API with test models and checks activation after restart. |
| `98d05b2` docs(console): explain sampling and policy activation | The local guide covers imports, run controls and offline browser tests. |

All 395 tests passed with Chromium and local test models. All seven hooks and JavaScript syntax checks passed.

### 2026-12-26 20:01 UTC+07:00 — Shared configuration and run storage

| Commit | Change |
|---|---|
| `090fe3f` refactor(pipeline): share run storage and YAML settings across stages | The API and CLI read the same YAML. Translation and validation share policy checks and run files. |
| `74c264f` fix(config): keep existing run locations with the default YAML | Existing runs and held-out reservations remain visible when PIPELINE_DATA_DIR is set. |

Check: 372 backend tests and all seven hooks passed. The calibration replay matched 136 files before the default directory adjustment.
