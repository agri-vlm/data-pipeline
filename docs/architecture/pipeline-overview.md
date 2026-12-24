# Pipeline overview

This pipeline builds an English–Vietnamese visual question answering (VQA) dataset for plant diseases and releases it in verified batches.

## Phases and stages

The dataset is built in two phases:

- **Phase 1 (English build):** ingests the primary source into Bronze, deduplicates images, links same-leaf photos, scores label and image quality, prunes to the target QA budget, and releases **Gold EN** after automated checks pass. [Ingestion](ingestion.md) specifies this flow in detail.
- **Phase 2 (Vietnamese build):** translates Gold EN into Vietnamese (`lang = vi`), validates every pair, runs blind audits, and releases **Gold VI**.

Across Phase 2, three workflows run:

1. **Data generation** loads the Gold EN handoff, optionally adds train-only synthetic pairs, and translates each pair into Vietnamese with a versioned glossary.
2. **Validation** scores each translated pair, routes it to `PASS`, `REPAIR`, or `HUMAN`, and gates the batch before release.
3. **Offline calibration** (`C1`–`C4`) re-measures the judges and Jev on a held-out audited sample whenever a model or prompt changes, then locks `decide()` rules and gate thresholds in `backend/configs/default.yaml`. Linker thresholds are calibrated separately from blind-audit results (see [Ingestion](ingestion.md#linking)).

Calibration follows four steps:

- `C1` — audited sample with images, split into a tuning set and a held-out check set.
- `C2` — prompt trials and planted-error cases for the validators.
- `C3` — judge and Jev metrics measured on the labelled cases.
- `C4` — locked prompt versions, `decide()` rules, and gate thresholds re-checked on the held-out set.

The step numbers below are the ones the code and reports use.

### Data generation (steps 1–3)

1. **Source pairs.** English question–answer pairs come from the Phase 1 Gold EN release. Optional synthetic pairs (`1b`, enabled in config) are generated for the train split only, after split assignment.
2. **Groups and split.** Same-leaf images are grouped and assigned to splits as whole groups; every QA pair inherits its image's split. [Ingestion](ingestion.md) owns the split ratio and linking rules, and [ADR 0001](../adr/0001-data-ingestion-groups-and-split-ledger.md) records why.
3. **Translation.** Machine translation (EN→VI) uses the versioned glossary mapping canonical crop and disease labels to Vietnamese. It flags `rare_disease`, `low_conf`, and `unseen_term` and writes outputs to Silver.

Every step records its model, prompt, glossary version, and raw output so runs stay reproducible.

### Validation (steps 4–8)

4. **Batch.** A batch holds `N` pairs, each carrying its English source, Vietnamese translation, `pair_id`, `run_id`, and `batch_id`.
5. **Pair signals**, computed for every pair:
   - `5.1` **Rule checks:** diagnosis answer disagrees with the reviewed label, mismatched numbers, leftover English, or wrong answer type. Only the number and leftover-English checks are implemented.
   - `5.2` **LLM judges:** three independent judges on distinct models score the pair and cast votes.
   - `5.3` **Jev** (the vision-capable escalation reviewer) reads the image, both texts, the rule flags, the three judge votes, and the translation flags, then decides whether to escalate. Visual evidence can escalate a pair, never pass it. Missing images or malformed structured verdicts escalate to `HUMAN`.
6. **`decide()`** applies hard rules first, then follows Jev:
   - `PASS` (terminal): no mandatory rule flag triggered and Jev does not escalate. Judge votes act through Jev rather than as a separate hard veto.
   - `REPAIR` (transient, max 1 retry): Jev marks the pair fixable; re-translate the same `pair_id` once and return to step 5.
   - `HUMAN` (`pending` until reviewed): triggered by any of:
     - a mandatory rule flag,
     - a pair still failing after its single repair attempt,
     - a missing image or malformed Jev verdict,
     - Jev requesting human review.
     Reviewers resolve `pending` to `accepted` or `rejected`.
7. **Batch gate.** Automated checks verify batch integrity and translation quality before blind audit and release (see the table below).
8. **Output and release.** Passing batches move to release; blocked batches produce a failure report grouped by `pair_id` and `group_id`. Reviewers inspect the report and evidence, fix or reject failing pairs, and re-run from `7.1` (upstream input faults route back to calibration or data preparation).

Final release requires:

- every asset has a verified rights basis for its release form,
- zero known image groups span two splits,
- no frozen test image changed split,
- linker metrics pass their pre-fixed thresholds ([Ingestion](ingestion.md#linker-measurement)),
- batch gates and blind audits (`7.6`, `7.8`) pass.

Each release writes a Gold snapshot, a SHA-256 manifest, and a dataset card derived from the manifest (source-by-source overlap against the ledger, rights basis per release form, foundation-model exposure marked `unknown` when unverifiable, and group/QA counts by source, capture setting, crop–disease, and question type).

| Gate | Check | Automation |
|---|---|---|
| 7.1 | Has every pair from step 4 reached a terminal outcome? | Initial |
| 7.2 | Does any diagnosis `question_vi` contain an alias of its own answer? Zero leaks required; ΔPMI reported as an indicator only. | Later |
| 7.3 | Is the share of normalized `answer_en` values with multiple `answer_vi` translations at or below threshold? | Initial |
| 7.4 | Do English and Vietnamese question templates map one-to-one (crop/disease masked)? Warning only. | Not scheduled |
| 7.5 | Is the text-only accuracy gap `VI − EN` at or below threshold on the same sample? | Later |
| 7.6 | Does the Wilson upper bound on post-repair human-audited error rate stay at or below threshold? | Manual |
| 7.7 | Does a vision model beat a shuffled-image baseline (`correct − shuffled ≥ threshold`)? | Later |
| 7.8 | Does the 95% CI upper bound on cross-split same-leaf leakage stay at or below threshold? | Later |

Notes on the gates:

- **7.1 reconciliation:** compares all `N` original `pair_id`s against current states (`PASS`, `accepted`, `rejected`, `pending`) and blocks if any pair is pending, missing, or duplicated. `rejected` pairs are excluded from release.
- **7.3 scope:** evaluated over release-eligible pairs (`PASS` and human-`accepted`).
- **7.6 and 7.8 blind audit:** seeded random samples (repaired QA with and without alias flags for `7.6`; cross-split image pairs for `7.8`) are stripped of model scores, judge votes, Jev verdicts, statuses, splits, and IDs, shuffled, and graded by reviewers who did not review those pairs earlier.
- The **Automation** column tracks when a check gets automated, not whether release needs it.

## Rules for every stage

- **Configuration:** models, thresholds, and the glossary path and version live in `backend/configs/default.yaml`. Prompts live in the `prompt_template.py` of the stage that uses them, each with a version. `load_pipeline_config()` in `backend/src/app_config.py` is the only code that reads the file; it returns a typed `PipelineConfig` with one field per section. The app validates it at startup and refuses to start on an unknown section or an invalid value. `providers` holds the connection and shared settings of each provider; `models` maps each role to its model and the settings that override them; `question_table` names the columns of the question table export; `translation` names the glossary file and its version; `translation_rules` lists the words that count as leftover English. A new section needs a `StrictConfig` model and a field in `PipelineConfig`, both in `app_config.py`.
- **Caching (planned):** model calls are not cached yet; an on-disk cache will let repeat runs reuse results. The canonical LLM cache key will hash the sample, image hash/bytes, provider/model revision, rendered prompt, generation options, glossary version, and rules version; a cache hit will still record which run used it. Image embeddings and match results will be cached separately in Silver.
- **Tracing and observability (planned):** every call, cache hit, retry, review, and gate event is logged locally by `run_id`, `batch_id`, `pair_id`, and `call_id`. For MLflow export, `backend/src/inference/` will capture call metadata while `backend/src/validation/service.py` publishes sampled non-cached pair traces after `decide()` (5% of `PASS`, 100% of `REPAIR` and `HUMAN`, one run per batch). Git remains the source of truth for prompts.
- **Run isolation:** each run writes its outputs to its own folder under `data/runs/<run_id>/`.

## Infrastructure

Status: proposed. The app currently runs locally with Uvicorn or a standalone Docker container; no MLflow, Databricks, Kaggle, or Docker Compose wiring exists in code yet. See the [local development guide](../development/local-development.md).

### Where each part runs

| Part | Local default | Cloud candidate | Notes |
|---|---|---|---|
| FastAPI pipeline orchestrator | Local CPU (Docker Compose planned) | VPS | Stages share on-disk caches and exchange Parquet/JSONL files. |
| Image models (SSCD, DINOv2-B, XFeat) | Local CPU on small samples | Cloud GPU (e.g. Kaggle GPU, internet off) | For offline GPU jobs, weights attach as datasets/models and `metrics.json` is logged back locally. |
| LLM calls (generation, translation, judges, Jev) | Local machine calling provider APIs | VPS | Responses cached on disk (planned); sampled traces go to MLflow (5% of `PASS`, 100% of `REPAIR`/`HUMAN`). |
| Non-model data steps | Local CPU | — | Medallion Parquet layers queried with DuckDB; see [Ingestion](ingestion.md#data-layers-and-storage). |
| Split ledger and review queue | Local PostgreSQL | Neon | Shared state across runs; see [Ingestion](ingestion.md#data-layers-and-storage). |
| Tracking (traces, metrics) | Local MLflow or Databricks Free | Self-hosted MLflow | Switchable via `MLFLOW_TRACKING_URI` with no code change. |

Databricks Free, if used, is a view rather than the system of record:

- Prompts come from each stage's `prompt_template.py` in git.
- `metrics.json` and linker metrics live in `data/runs/<run_id>/` and the release manifest, so past metrics can always be re-logged elsewhere.

Open questions from the [Databricks Free Edition limitations](https://docs.databricks.com/aws/en/getting-started/free-edition-limitations):

- Free Edition is for non-commercial use only; confirm the project qualifies.
- An account is capped at one workspace with no stated user limit; confirm whether the four-person team can share one workspace.
- Free Edition carries no SLA and inactive accounts may be deleted; decide whether that risk is acceptable for tracking history.

## Phase 1 → Phase 2 handoff contract

Phase 1 (Gold EN) and Phase 2 (Gold VI) share one release schema, where Phase 2 changes only `lang`, `question`, and `answer`. When Phase 2 loads Gold EN into a translation/validation run, fields map as follows:

| Gold EN field | Run handoff field | Purpose |
|---|---|---|
| `qa_id` | `pair_id` | Stable pair identifier across retries and gates |
| `image_id` | `image_id` | Links to the image record and split ledger |
| *(resolved from Bronze/Silver)* | `image_ref` | Local path or URI to image bytes |
| `split_group_id` | `group_id` | Same-leaf group identifier |
| `split` | `split` | Assigned split (`train`, `val`, `test`) |
| `question_category` | `question_category` | Needed by `rules.py` and diagnosis alias checks (`7.2`) |
| `question`, `answer` | `question_en`, `answer_en` | Source English text |
| `crop`, `disease`, `category`, `severity` | `labels` | Canonical labels for glossary and rule checks |

Run records add `run_id`, `batch_id`, `question_vi`, `answer_vi`, `translation_flags`, `attempt`, and `status`, while preserving Phase 1 flags (`orig_split`, `label_suspect`, `quality_flags`, `low_res`, `cognitive_level`, `q_mentions_label`) for audit and ablation.

## Module layout (current scaffold)

Status: scaffold. `backend/src/main.py` loads the YAML config, mounts the feature routers under `/api/v1`, and serves `/health` outside the version because probes must not change with the API; `backend/src/inference/` builds the models, so far for OpenAI only. `backend/src/translation/question_table.py` exports the question table and `backend/src/translation/service.py` translates sentences; both are called from Python, not from an endpoint. `backend/src/validation/rules.py` flags mismatched numbers and leftover English; no stage calls it yet. The other modules below hold docstrings defining their planned responsibilities and are not yet implemented.

- `backend/src/translation/service.py` — translates each distinct question or answer once with the model of the `translation` role, using the prompt in `prompt_template.py` and the glossary CSV named in the config. No glossary is set until the source data is chosen. It appends each result to a JSONL file and skips finished sentences on the next run, and stops when the prompt or glossary changed without a new version ([how to run it](../development/local-development.md#translate-sentences)). A `failed` row is a sentence without a usable response; it does not enter validation. Loading the Phase 1 handoff (failing fast on missing or conflicting assignments), setting the translation flags and writing the run batch are not implemented.
- `backend/src/translation/question_table.py` — exports the unique `train` questions with their counts as a CSV for translators to fill in, plus a manifest naming the source release. Importing the filled table is not implemented.
- `backend/src/validation/service.py` — runs rule checks (`rules.py`), three judges, Jev (requiring a valid image and structured verdict), `decision.py`, single-pass repair, `gate.py`, and sampled MLflow trace export.
  - `backend/src/validation/rules.py` — pure rule checks (`5.1`) on one English text and its translation. `check_translation()` returns a list of flags, each naming the rule and its details, and leaves the decision to `decision.py`. A spelled-out number translated as a digit is a known false alarm. The label match and answer type checks are not implemented.
  - `backend/src/validation/decision.py` — pure routing policy (`6`) into `PASS`, `REPAIR`, or `HUMAN`.
  - `backend/src/validation/gate.py` — batch-level gates (`7`), starting with completeness (`7.1`) and translation consistency (`7.3`).
- `backend/src/inference/` — `model_factory.py` holds the `providers` and `models` config sections and builds Pydantic AI objects from them: one provider with a shared client per provider in use, and one model per role. The lifespan stores them in `app.state.providers` and `app.state.models` and closes the clients at shutdown.
- `backend/src/calibration/` — offline calibration (`service.py`, `metrics.py`; no HTTP router) reusing validation parsing and `decision.py` on `C1`/`C2` to compute `C3` and lock `C4` thresholds without leaking tuning data into the held-out check set.
- `backend/src/runs/` — endpoints to browse runs, rejected rows, and batch reports.

Planned next: `backend/src/ingestion/` (source adapters, union-find linker, PostgreSQL split ledger and review queue), Phase 1 curation jobs, synthetic QA generation (`1b`, in its own package), automated statistical gates (`7.2`, `7.5`, `7.7`, `7.8`), and a review UI. `backend/notebooks/` will import from `backend/src/` for EDA and prompt exploration.
