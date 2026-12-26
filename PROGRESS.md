# Progress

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

### 2026-12-25 23:40 UTC+07:00 — Validation pipeline (steps 4.3–4.5)

| Commit | Change |
|---|---|
| `159716e` feat(validation): add pair-level deterministic rules and answer_type | Check input, numbers, leftover English, missing glossary terms, answer type, answer leak, and warning-level added labels |
| `09816dc` feat(validation): add independent judge panel evaluation | Run independent judge agents in parallel with isolated failure handling |
| `dab1515` feat(validation): add verdict schema, decision policy and service | Persist resumable verdicts per `(pair_id, attempt)` with policy pinning, one-repair routing, and `POST /api/v1/validation` |
| `7dcc210` refactor(validation): wire check_pair and JudgePanel and fix review findings | Connect full rules and judge panel in lifespan, normalize blank corrections, and ignore covered shorter glossary terms |
| `a7a3f6e` refactor(validation): tighten rules, judges and service and update prompts | Guard image path traversal and run ID mismatches, simplify adapters, and refine translation and judge prompts (`draft-4`, `val-draft-2`) |

Check: 234 backend tests and all 7 pre-commit hooks passed. On 100 random `phase1-en-v3.2` pairs with `openai:gpt-6-luna` (`gen=low`, `val=medium`, updated prompts), attempt 1 had 0 blocking rule errors and 300/300 valid judge votes; 16 of 19 repaired pairs passed attempt 2 (final: 97 pass, 3 pending), and full-batch resume took 0.005 s with 0 model calls.

### 2026-12-25 21:10 UTC+07:00 — HLD diagram and stage docs alignment

| Commit | Change |
|---|---|
| `599596f` docs(architecture): redraw hld diagram and align stage docs | Redrew the HLD diagram, removed Jev, renamed Gold EN/VI to Curated English/Gold, and aligned stage docs |

Check: 171 backend tests and all pre-commit hooks passed.

### 2026-12-25 10:58 UTC+07:00 — Translation and repair

| Commit | Change |
|---|---|
| `d5c7482` feat(generation): translate selected pairs and resume saved attempts | Check glossary coverage before inference and retain the first translation when validation requests a repair |
| `cad3e73` fix(translation): limit glossary hints and flag added labels | Supply only source terms and check each translated field for new labels |

Check: 162 backend tests and all pre-commit hooks passed. On the same 50 training pairs, the live rerun removed all 15 previously observed crop additions. One new question revealed the diagnosis and was repaired. Three other label warnings were false positives.

Follow-up: The text glossary and configurable column mapping passed 169 backend tests. The same 100 training pairs returned valid records in both direct and offline batch tests. See the [translation smoke test](docs/architecture/translation.md#smoke-test-on-100-training-pairs).

### 2026-12-23 18:30 UTC+07:00 — OpenAI provider

| Commit | Change |
|---|---|
| `3d228c1` feat(inference): add the openai provider adapter | A role in the config can use an OpenAI model |

Check: 85 tests and all hooks passed on the PR; one real text request succeeded.

### 2026-12-23 17:58 UTC+07:00 — Question table for translators

| Commit | Change |
|---|---|
| `32461e4` feat(generation): export unique train questions for translator review | Translators review each unique training question once instead of every pair |
| `6c1be6b` docs: remove the okf metadata bundle | No tool read the bundle; `docs/README.md` is the only reading map |

Check: 72 tests and all hooks passed on `main`. The column names are not yet compared with the real source file.

### 2026-12-23 10:07 UTC+07:00 — Review console: start runs from selected data

| Commit | Change |
|---|---|
| `90e0387` feat(frontend): show saved run records in one table format | Only steps with a saved record appear; tables and states share one format |
| `f2f1adf` feat(frontend): add class distribution to dashboard and batches | Class counts are visible for source images and for a batch |
| `9e312e7` feat(frontend): add activity screen for dataset changes | Each change shows who made it, both values and the reason |
| `128e74d` feat(frontend): show service health on every screen | A silent service is visible before a run starts |
| `58a5574` feat(frontend): add source flow from file to schema | A new file is mapped to the label schema before ingestion |
| `6912d12` refactor(frontend): name runs after the lld v10 stages | Run names match the blocks of the design board |
| `77ebbf5` feat(frontend): start runs from selected data | No run starts until a person selects the data and the number of pairs |
| `ed827ea` feat(frontend): center search and group menu by data and review | Service health shows on the dashboard only; batches and glossary sit under Data, blind audit under Review |
| `e358c20` feat(frontend): group class tables by crop and frame every table | Crop and disease have their own columns; each crop shows its total |
| `1599322` feat(frontend): split translation from validation runs | Runs follow the pipeline order; a batch has a translation run, then a validation run |
| `76a7ce2` feat(frontend): add a source from an upload or a url | A person adds data with files or a Hugging Face link, not with a server path |
| `8ef5647` refactor(frontend): remove sample data and simulated runs | Lists are empty until the backend has endpoints; only the health check calls the API |

Check: every screen renders at each commit in a script with a stubbed page; the final version was used in a browser at 1440 px and 420 px. The screens hold no sample data and the backend is unchanged.
