# Progress

### 2027-01-01 16:12 UTC+07:00 — Blind audit of a batch sample (#39)

| Commit | Change |
|---|---|
| `332ae36` refactor(calibration): share the agreement statistics and add a bound | Moved `Rate`, `Agreement` and `calculate_agreement` to `backend/src/statistics.py` and added the one-sided hypergeometric upper bound. |
| `7b4a67d` feat(validation): run a blind audit to estimate the batch error rate | Added `backend/src/audits/` (sample, grades, routes), the gate checks `error_rate_group_1` and `7.6`, the status `passed`, and the `audit` section of the pipeline YAML with all limits. |
| `541f71c` feat(console): grade the blind audit and show its result | Added the grading screen and the audit results on Batches. Removed the prototype with mock data. |
| `da289c5` docs: describe the blind audit | Updated `batch-gate.md`, `requirements.md`, `pipeline-overview.md`, `ingestion.md` and `local-development.md`. |

Check: `uv run pre-commit run --all-files`, `node --check`, 825/825 backend tests with PostgreSQL and 41/41 Playwright Chromium tests passed, 0 skipped. On a real API with PostgreSQL, one batch went from `ready_for_audit` to `passed` and another to `blocked`. Two independent reviews (`mistral-5-0-flash` max and `claude-opus-5-6` high) ran. All Must-fix and Should-fix findings were fixed and have regression tests.

### 2027-01-01 14:20 UTC+07:00 — Provider batch inference for API runs (#7)

| Commit | Change |
|---|---|
| `bb9235f` feat(inference): send API run requests in provider batches | Ported and hardened `ProviderBatches`, `BatchedModel`, `run_wave`, `delivery` (`live`/`batch`), `pending_batches` summary, `capabilities.batch_delivery`, pre-flight `batch_encode` checks, `ModelPrice.for_batch` with optional `batch_input_price`/`batch_output_price` and `price_ratio` fallback, crash-safe usage metering, retryable cancel on stopped runs, and `close()`/`cancel()` separation. |
| `eb4e453` feat(console): add batch delivery controls, pending status and batch pricing | Added Direct/Batch delivery selector (auto-sizing `processing_size` to `selected_pairs` in batch mode), delivery-filtered cost estimates, Dashboard pending-batch status, batch-rate cost labels, and `Cancel batches` action on failed batch runs. |
| `2d5e1d8` test(inference): cover provider batch lifecycle, cancel, failures and console e2e | Added unit, integration, and Chromium Playwright E2E tests covering waves, stop/resume, cancel retries, partial failures, judge quota refusals, lone 4xx judge errors, dated model crash recovery, invalid-output token accounting, and live shutdown. |
| TBD docs: document provider batch delivery and update progress | Updated `pipeline-overview.md`, `local-development.md`, and `requirements.md` (`FR-RUN-2`, `FR-CON-7`). |

Check: `uv run pre-commit run --all-files`, `node --check`, 717/717 backend pytest tests (13 PostgreSQL tests skipped without `TEST_REVIEW_DATABASE_URL`) and 23/23 Playwright Chromium E2E tests passed. Dual independent review (`mistral-5-0-flash` max + `claude-opus-5-6` high) findings (M1–M6, SF1–SF5) were fixed and re-verified.

### 2027-01-01 11:12 UTC+07:00 — Prompt versioning, separated metrics and live production activation (#41)

| Commit | Change |
|---|---|
| `36b4ff8` feat(api): add prompt versioning, metrics and live production | Added `backend/src/prompts/` for immutable `translation` and `validation` prompt versions, line diffs, separated calibration (`refine`, `grid`, `final`, per-judge and planted) and API run metrics, and live activation/deactivation of verified `locked.yaml` policies serialized with `SettingsService` through `PipelineRuntimes.lock`. |
| `62e5f96` feat(console): add prompts screen, live production and run links | Added the Prompts screen with version creation, diffing, live activation, separated metrics and production controls, plus active prompt links on Calibration and exact run prompt links on Dashboard. |
| `4e30e36` test(api): cover prompt versioning, production and console e2e | Added 34 integration tests in `test_prompts.py` (including concurrent switches, corrupt-file quarantine, tamper fallback and `model-choices.json` precedence) and the Playwright console workflow test in `test_console_e2e.py`. |
| `e46eba6` docs: document prompt versioning and live production activation | Updated `AGENTS.md`, `calibration.md`, `pipeline-overview.md`, `requirements.md` (`FR-CAL-4`, `FR-CON-6`), `translation.md` and `local-development.md`. |

Check: `uv run pre-commit run --all-files`, `node --check`, backend pytest (including rebased `main` #64; 13 PostgreSQL tests skipped without `TEST_REVIEW_DATABASE_URL`) and 21/21 Playwright Chromium E2E tests passed. Independent pre-merge review findings (MF1, SF1–SF7, N1–N4, N6) were fixed and re-verified.

### 2027-01-01 01:12 UTC+07:00 — Report a translation that writes the same run (#33)

| Commit | Change |
|---|---|
| `1f857e2` fix(runs): report a translation that writes the same run | Validation takes a shared lock before it reads the translations, and returns 409 while translation writes the same run. A policy file is written to a temporary file and then replaced. |
| `4c8d076` fix(validation): take the validation lock before the translations | A second validation of the same run is refused before it reads the translations, so it cannot stop a repair of the first one. |

Check: `uv run pre-commit run --all-files` and 656/656 pytest tests (including PostgreSQL and Playwright, 0 skipped) passed. The process was stopped 60 times during the policy write: no policy file was damaged and each retry passed. The same probe damaged the file 60 times before the fix. Repeated duplicate requests did not stop a validation that repairs pairs in 8 trials.

### 2026-12-31 23:10 UTC+07:00 — Pick the model of each role from the YAML list (#62)

| Commit | Change |
|---|---|
| `04ef9b2` refactor(settings): pick the model of each role from the YAML list | The Settings screen only picks an entry of `model_options` for each role. Removed the console fields for keys, base URLs, prices and thinking levels, `POST /settings/models/check` and the policy confirmation. |
| `1c553d8` docs: describe the model choices on the console | Rewrote the guide and the architecture pages, with the steps to move a saved key to `.env`. |
| `e9ff831` test(settings): cover prices that are not finite and an empty list | Added the cases that the review asked for. |
| `614f620` fix(validation): compare the judges also when one has no model | A save now refuses a judge with the model of the translation also when the judge panel is not complete. |

Check: `uv run pre-commit run --all-files`, `node --check`, and 651/651 pytest tests (including PostgreSQL and Playwright, 0 skipped) passed. A probe of the running API with a local fake provider found no wrong model after 20 saves that raced with a run start. No call reached the real OpenAI API.

### 2026-12-31 17:46 UTC+07:00 — Model settings on the console (#44)

| Commit | Change |
|---|---|
| `0aaec47` refactor(pipeline): gather the model-dependent parts in a runtime | `PipelineRuntimes` owns the model clients and `RunService` of each configuration until shutdown. |
| `0962ece`, `619d633` feat(api): change models and save provider keys | `GET` and `PUT /settings/models` change the models without a restart. Each key stays in a separate private file and goes only to its own base URL. |
| `da7ad69`, `23bf085` feat(api): guard a model save | A save is refused when a value is invalid, a model is unknown or a run is active. It asks to confirm when the active policy would be lost. |
| `9d09100`, `bb9380d`, `52011ab` feat: list models, save prices and use both in the command | `POST /settings/models/check` lists the provider models. Saved prices set the run cost. The calibration command uses the saved keys and base URL. |
| `b8d45e0` feat(console): add the settings screen for models, prices and keys | The Settings screen edits models, thinking levels, prices, base URL and API key. |
| `3a5e74b` docs: describe the saved model settings | Documented the routes, the saved files and the rules, and added `FR-CON-5` and `NFR-SEC-4`. |
| `5c9ffc9`, `08e5c9c`, `5b37c5c`, `f5c2cc3` fix(api): close the review and probe findings | Fixed the race between a save and a run start, the answers to a broken provider, prices that are not finite, and invalid base URLs. The API reads the locked policy only at startup. |

Check: `uv run pre-commit run --all-files`, `node --check`, and 713/713 pytest tests (including PostgreSQL and Playwright, 0 skipped) passed. A dry run of 5 pairs on the real OpenAI API passed for the connection check, the save and the translation. No judge call reached the real API.

### 2026-12-31 14:22 UTC+07:00 — Edit and delete input data (#55)

| Commit | Change |
|---|---|
| `19d3145` feat(api): add safe edit and delete for datasets and raw sources | Added `PATCH` and `DELETE /datasets/{dataset_id}`, `DELETE /ingestion/sources/{name}/{revision}`, and `notes` on raw sources. A delete returns `409` when a run, calibration, dataset or source uses the data, or when a file that can hold a reference is not readable. |
| `6d02b52` feat(console): edit and delete input data on the sources screen | The Sources screen has Rename, Edit and Delete with a confirmation dialog, and refreshes the lists and statistics after each action. |
| `8db8202` docs: describe edit and delete of input data | Documented the new routes, the delete rules and the delete order, and added `FR-ING-5`, `FR-ING-6` and `FR-CUR-6`. |

Check: `uv run pre-commit run --all-files`, `node --check`, and 614/614 pytest tests (including PostgreSQL and Playwright, 0 skipped) passed.

### 2026-12-31 13:30 UTC+07:00 — Source viewer table mode (#58)

| Commit | Change |
|---|---|
| TBD feat(console): add reader/table view toggle to source viewer | Added a view mode toggle in the SourceViewer header. Reader mode keeps the vertical layout. Table mode shows pairs as a table with columns for #, pair_id, question, answer, crop, disease, question_type and split. The current page is cached so switching modes does not re-call the API. The viewer is 1400px wide in both modes. |
| TBD test(console): cover source viewer mode switching | Extended the Chromium E2E test to verify switching between reader and table modes and pagination in both modes. |
| TBD docs(console): document the source viewer view toggle | Updated the local development guide to describe the Reader and Table view modes in the source window. |

Check: `node --check` passed for `frontend/screens/sources.js`, Python syntax check passed for the E2E test.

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
