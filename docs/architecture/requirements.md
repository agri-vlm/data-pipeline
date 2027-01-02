# Requirements

This page lists what the system provides and what it guarantees. The owner document defines the behavior. **Implemented** means that the code does it. **Partial** names the gap. **Planned** means that no code does it.

## Functional requirements

| ID | Stage / Area | Requirement | Status | Owner doc |
|---|---|---|---|---|
| FR-ING-1 | Ingest | Stage local files (CSV, Parquet, JSON, JSONL, JPEG, PNG, WebP, ZIP) before schema selection | Implemented | [Raw data ingestion](raw-data-ingestion.md) |
| FR-ING-2 | Ingest | Preserve original bytes, names, SHA-256 hashes and provenance in Bronze | Implemented | [Raw data ingestion](raw-data-ingestion.md) |
| FR-ING-3 | Ingest | Profile each table separately with row counts, types, nulls and mapping suggestions | Implemented | [Raw data ingestion](raw-data-ingestion.md) |
| FR-ING-4 | Ingest | Refuse ZIP members with unsafe paths, symlinks or encryption | Implemented | [Raw data ingestion](raw-data-ingestion.md) |
| FR-ING-5 | Ingest | Edit licence, provenance and notes on a published raw source | Implemented | [Raw data ingestion](raw-data-ingestion.md#workflow-and-api) |
| FR-ING-6 | Ingest | Delete a raw source when no dataset, Silver join or image reference blocks it | Implemented | [Raw data ingestion](raw-data-ingestion.md#source-deletion) |
| FR-BRZ-1 | Bronze | Store images by content hash and one snapshot per source revision | Implemented | [Ingestion](ingestion.md#bronze-layout) |
| FR-BRZ-2 | Bronze | Commit the manifest last; retries reuse the completed snapshot | Implemented | [Raw data ingestion](raw-data-ingestion.md) |
| FR-SLV-1 | Silver | Map source columns to canonical fields and join an optional metadata table | Implemented | [Raw data ingestion](raw-data-ingestion.md) |
| FR-SLV-2 | Silver | Separate usable rows from quarantine with named reasons | Implemented | [Raw data ingestion](raw-data-ingestion.md) |
| FR-CUR-1 | Curated | Validate imported Parquet files against the curated pair contract | Implemented | [Pipeline overview](pipeline-overview.md#datasets-and-selections) |
| FR-CUR-2 | Curated | Publish eligible Silver rows through the curated importer with licence and confirmed rights | Implemented | [Raw data ingestion](raw-data-ingestion.md) |
| FR-CUR-3 | Curated | Confirm selections with criteria, column mapping and ordered pair IDs | Implemented | [Pipeline overview](pipeline-overview.md#datasets-and-selections) |
| FR-CUR-4 | Curated | Group images by same-leaf content and assign splits by group | Partial: one source, from the command line, without the split ledger | [Ingestion](ingestion.md#phase-1-curation-bronze--curated-english) |
| FR-CUR-5 | Curated | Generate more QA pairs from a model for new images | Planned | [Ingestion](ingestion.md#more-qa-pairs) |
| FR-CUR-6 | Curated | Rename a dataset or delete it when no run or calibration references it | Implemented | [Pipeline overview](pipeline-overview.md#datasets-and-selections) |
| FR-CAL-1 | Calibration | Refine prompts on tuning folds with Fleiss' kappa agreement | Implemented | [Calibration](calibration.md#prompt-refinement) |
| FR-CAL-2 | Calibration | Run a grid search over model combinations on tuning folds | Implemented | [Calibration](calibration.md#grid-search) |
| FR-CAL-3 | Calibration | Test the candidate on held-out data and lock the configuration | Partial | [Calibration](calibration.md#not-measured-yet) |
| FR-CAL-4 | Calibration | Attribute refine, grid and held-out final metrics separately to translation and validation prompt versions | Implemented | [Pipeline overview](pipeline-overview.md#prompts-and-production-policy) |
| FR-TRN-1 | Translation | Load Curated English pairs and assign gate batches | Implemented | [Translation](translation.md) |
| FR-TRN-2 | Translation | Translate each pair with glossary term matching per field | Implemented | [Translation](translation.md#glossary) |
| FR-TRN-3 | Translation | Save each translation immediately to the full artifact | Implemented | [Translation](translation.md#full-artifact) |
| FR-TRN-4 | Translation | Export the unique training questions to a CSV for translators | Implemented | [Translation](translation.md) |
| FR-RUN-1 | Runs | Translate and validate a confirmed selection in resumable chunks | Implemented | [Pipeline overview](pipeline-overview.md#api-runs) |
| FR-RUN-2 | Runs | Send the model requests of a chunk in provider batches at the batch price, with resume, cancel and shutdown that keep completed results | Implemented | [Pipeline overview](pipeline-overview.md#batch-delivery) |
| FR-VAL-1 | Validation | Check each pair against seven deterministic rules | [Partial](#pair-rules) | [Validation](validation.md#rules) |
| FR-VAL-2 | Validation | Gather votes from three independent judges | Implemented | [Validation](validation.md#steps) |
| FR-VAL-3 | Validation | Route each pair to PASS, REPAIR or HUMAN by vote count | Implemented | [Validation](validation.md#routes) |
| FR-VAL-4 | Validation | Repair a failed pair one time with judge feedback | Implemented | [Validation](validation.md#routes) |
| FR-REV-1 | Human review | Queue pending pairs as review items in PostgreSQL | Implemented | [Validation](validation.md#human-review) |
| FR-REV-2 | Human review | Accept, edit or reject a pair with reviewer ID and note | Implemented | [Validation](validation.md#human-review) |
| FR-REV-3 | Human review | Apply saved decisions to run counts and pair lists on read | Implemented | [Validation](validation.md#human-review) |
| FR-GAT-1 | Batch gate | Check that every pair has exactly one final result | Implemented | [Batch gate](batch-gate.md#deterministic-checks) |
| FR-GAT-2 | Batch gate | Check that verdicts match the Curated English source | [Partial](#deterministic-batch-checks) | [Batch gate](batch-gate.md#deterministic-checks) |
| FR-GAT-3 | Batch gate | Check that the checked text is unchanged after validation | Implemented | [Batch gate](batch-gate.md#deterministic-checks) |
| FR-GAT-4 | Batch gate | Check for incorrect merges in Vietnamese answers | [Partial](#deterministic-batch-checks) | [Batch gate](batch-gate.md#deterministic-checks) |
| FR-AUD-1 | Blind audit | Select a sample of pairs for blind human grading, with two graders for a part of it | Implemented | [Batch gate](batch-gate.md#blind-audit) |
| FR-AUD-2 | Blind audit | Block a batch when the upper bound of an error rate is above its ceiling, and report the rater agreement | Implemented | [Batch gate](batch-gate.md#statistical-checks) |
| FR-AUD-3 | Blind audit | Compare the language bias of Vietnamese and English with the text-only check and PMI | Planned | [Batch gate](batch-gate.md#statistical-checks) |
| FR-REL-1 | Release / Gold | Check all batches together against the release conditions | Planned | [Release](release.md#conditions) |
| FR-REL-2 | Release / Gold | Write the Gold snapshot, SHA-256 manifest and dataset card | Planned | [Release](release.md#output) |
| FR-CON-1 | Review Console | Import Parquet files and confirm selections | Implemented | [Local development](../development/local-development.md#import-and-select-a-sample) |
| FR-CON-2 | Review Console | Start, monitor, cancel and resume API runs | Implemented | [Local development](../development/local-development.md#run-translation-and-validation) |
| FR-CON-3 | Review Console | Review pending translations in a two-pane layout | Implemented | [Local development](../development/local-development.md#review-translations) |
| FR-CON-4 | Review Console | Run the batch gate and read its report | Implemented | [Local development](../development/local-development.md#run-the-batch-gate) |
| FR-CON-5 | Review Console | Choose the model of each role from the configured list without a restart | Implemented | [Local development](../development/local-development.md#choose-the-models-on-the-console) |
| FR-CON-6 | Review Console | Version, compare and activate prompts live, inspect separated metrics and activate a verified production policy without a restart | Implemented | [Local development](../development/local-development.md#manage-prompts-and-production) |
| FR-CON-7 | Review Console | Choose live or batch delivery when starting a run, and see the pending provider batches and the batch-priced cost | Implemented | [Local development](../development/local-development.md#run-translation-and-validation) |
| FR-CON-8 | Review Console | Grade the blind audit sample of a batch in a two-pane layout | Implemented | [Local development](../development/local-development.md#grade-the-blind-audit) |

## Non-functional requirements

| ID | Category | Requirement / Target | Current mechanism | Status |
|---|---|---|---|---|
| NFR-INT-1 | Integrity | Original source bytes are never modified after Bronze commit; only an explicit operator delete removes them | Content-hash storage with manifest-last commit; delete requires exclusive locks and reference checks | Implemented |
| NFR-INT-2 | Integrity | Each read verifies the file against its SHA-256 | Dataset store compares bytes on every read | Implemented |
| NFR-INT-3 | Integrity | A run keeps its artifacts isolated from other runs | Artifacts under `api-runs/<mode>/<run_id>/`; checkpoint and lock at `api-runs/<run_id>.{json,lock}` | Implemented |
| NFR-REL-1 | Reliability / Recovery | A failed or cancelled run can resume from the last checkpoint | Chunk-level checkpoints with saved translations and verdicts | Implemented |
| NFR-REL-2 | Reliability / Recovery | A completed run cannot resume | Status check refuses resume on `completed` | Implemented |
| NFR-REL-3 | Reliability / Recovery | Review queue recovers missing items after a crash | Startup and resume recover from saved checkpoints | Implemented |
| NFR-CON-1 | Concurrency | Only one active execution per run | File lock beside the checkpoint | Implemented |
| NFR-CON-2 | Concurrency | Only one API worker per data directory | Documented constraint; no multi-worker coordination | Partial |
| NFR-REP-1 | Reproducibility | Each run pins its model, prompt, glossary and policy version | Policy files in the run folder with SHA-256 digests | Implemented |
| NFR-REP-2 | Reproducibility | A repeated model call is not paid again | Disk cache keyed by request hash | Implemented |
| NFR-REP-3 | Reproducibility | The same config seed gives the same split assignment | Deterministic assignment by group (design) | Planned |
| NFR-SEC-1 | Security | The API has no login; bind to localhost only | Image binds `0.0.0.0`; documented `docker run -p 127.0.0.1:8000:8000` limits host exposure | Partial |
| NFR-SEC-2 | Security | Cross-origin POST requires `application/json` | Run, gate and prompt routes use `require_json`; a calibration step checks the type itself, for every origin; the two upload routes need `application/octet-stream`; the other routes with a JSON body return 422 for another type. `POST /api/v1/ingestion/sources/{name}/{revision}/verification` has no body and no check | Partial |
| NFR-SEC-3 | Security | ZIP members with unsafe paths, symlinks or encryption are refused | Archive validator rejects before reading | Implemented |
| NFR-SEC-4 | Security | API keys stay in the environment or `.env` | Never committed, saved or returned by the API | Implemented |
| NFR-OBS-1 | Observability / Cost | Each run records token usage and estimated cost per model | `MeteredModel` accumulates usage in the run summary | Implemented |
| NFR-OBS-2 | Observability / Cost | Each model call, cache hit and retry goes to a local log | Structured logging at INFO level | Partial |
| NFR-OBS-3 | Observability / Cost | Traces export to MLflow for analysis | Not connected yet | Planned |
| NFR-PER-1 | Performance / Latency | Translation latency per pair | TBD | Partial |
| NFR-PER-2 | Performance / Latency | Batch gate latency for a full run | TBD | Partial |
| NFR-USA-1 | Usability | A reviewer can decide a pair with keyboard shortcuts | A, E, R, P, N, Esc shortcuts in the review console | Implemented |
| NFR-ACC-1 | Accessibility | Console meets a conformance level | TBD | Planned |

## Checks

These tables list the checks on translated pairs and on batches, and the error that each check finds. The owner document gives the exact pass rule. [Release](release.md#conditions) lists the conditions for all batches together.

### Pair rules

Code checks each pair before the judges see it. A blocking rule sends the pair to a person, and the judges do not run. [Validation](validation.md#rules) owns these rules.

| ID | Purpose | Effect | Status | Gap |
|---|---|---|---|---|
| `input` | Find a pair with empty text, or with an image that is missing or not readable | Blocks the pair | Partial | Reads only the file header, so a damaged image can pass. Does not check images without `validation.images_root`. |
| `missing_label` | Find a crop or disease name that the translation lost or changed | Blocks the pair | Implemented | — |
| `added_label` | Find a crop or disease name that the English source does not have | Warns the judges | Implemented | — |
| `number_mismatch` | Find a number that the translation lost, added or changed | Blocks the pair | Implemented | — |
| `answer_type` | Find an answer that changed its type, for example "yes" translated as "no" | Blocks the pair | Partial | Checks only yes/no answers and closed answers that are a number. |
| `leftover_english` | Find English words that stay in the Vietnamese text | Blocks the pair | Implemented | — |
| `answer_leak` | Find a diagnosis question that the translation made easy, because it now names the disease | Blocks the pair | Partial | Knows only the English name and its glossary translation. Other Vietnamese names of the disease pass. |

### Deterministic batch checks

Code checks the full batch after validation and human review. [Batch gate](batch-gate.md#deterministic-checks) owns these checks.

| ID | Purpose | Effect | Status | Gap |
|---|---|---|---|---|
| `one_result_per_pair` | Find pairs that were lost, or that still wait for a repair or a review | Blocks the batch | Implemented | — |
| `same_english_source` | Find pairs whose English source, image, group or split changed after selection | Blocks the batch | Partial | Does not check the Phase 1 blind image audit record, because this record does not exist yet. |
| `checked_text_unchanged` | Find text or policies that changed after validation | Blocks the batch | Implemented | — |
| `no_incorrect_merges` | Find different English labels that became one Vietnamese answer, and one Vietnamese question on one image with different answers | Blocks the batch | Partial | Does not find one English label that has different Vietnamese translations. |

### Statistical checks

These checks estimate what the deterministic checks cannot see. The first three use the grades of the [blind audit](batch-gate.md#blind-audit). [Batch gate](batch-gate.md#statistical-checks) owns the formulas and the limits.

| Check | Purpose | Effect | Status |
|---|---|---|---|
| `error_rate_group_1` | Estimate the wrong translations among pairs that passed on the first attempt | Blocks the batch | Implemented |
| `error_rate_group_2` | Estimate the wrong translations among pairs that passed after a repair or that a person accepted | Blocks the batch | Implemented |
| Rater agreement | Show if two graders agree, and thus if the error rates are reliable | Reports only | Implemented |
| Text-only check | Show if a model can answer the Vietnamese question without the image more often than the English one | Warns | Planned |
| PMI | Show which Vietnamese words give away the answer | Warns | Planned |

The [monitoring measures](batch-gate.md#monitoring) are also planned. They do not block a batch.
