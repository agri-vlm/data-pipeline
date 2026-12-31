# Progress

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

### 2026-12-26 07:37 UTC+07:00 — Calibration reliability

| Commit | Change |
|---|---|
| `0ae680b` refactor(calibration): reuse fold outcomes and simplify grading | Fold totals and the paired bootstrap use the same graded outcomes |
| `0be7429` fix(calibration): reserve held-out groups across runs atomically | A shared lock protects the check and the marker write |
| `7be32ca` fix(calibration): stop if a run folder cannot be cleared | Stale attempts cannot hide calls from the cost calculation |
| `7e9d66a` fix(inference): index cached responses by byte offset on disk | A temporary SQLite index keeps the response history out of memory |

Check: 366 backend tests and all 7 hooks passed. Eight processes competed for one leaf group. Exactly one reserved it. An offline replay of 50 pairs matched all five saved artifacts byte for byte with no provider calls.

### 2026-12-26 00:56 UTC+07:00 — Calibration commands

| Commit | Change |
|---|---|
| `50dac01` feat(calibration): add metrics and sample division | Held-out and folds never share a leaf group; bounds stay valid with zero errors |
| `2ab44e4` feat(inference): cache model responses on disk for calibration | An identical call is paid once, also after an interruption |
| `92576e4` fix(inference): refuse settings the provider never receives | Two combinations cannot differ only in a setting that the provider ignores |
| `d361665` feat(calibration): add candidate and threshold settings | Models, prices and thresholds stay in the config, with no default thresholds |
| `24ecaeb` feat(calibration): add blind grading sheet export and loading | People grade without seeing the model or the votes |
| `357ab10` feat(calibration): plant known errors in translations | Natural errors are rare, so known errors measure the judges |
| `c812652` feat(calibration): add baseline and refinement settings | The config names the baseline and the models that refine the prompts |
| `e29096e` feat(calibration): run one combination with verdicts and cost | A combination runs through the unchanged translation and validation services |
| `33bb9ba` feat(calibration): add candidate selection and final test rules | The report gives a reason for each choice and rejection |
| `60c1799` feat(calibration): add the refine, grid and final commands | Each step stops for grades and continues when run again |
| `8cc2951` feat(calibration): let one model fill several roles for a smoke test | A smoke test can run with fewer than four models |

Check: 362 backend tests and all 7 pre-commit hooks passed. A live smoke test on 50 pairs with `openai:gpt-6-luna` in every role finished `refine`, `grid` and `final` with 716 paid calls and 0 invalid votes. A rerun of `final` made 0 calls. An agent filled in the grades and the thresholds accepted everything, so the result chooses no model.
