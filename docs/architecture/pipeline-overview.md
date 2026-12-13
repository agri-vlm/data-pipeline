# Pipeline overview

The pipeline prepares an English–Vietnamese VQA dataset for plant diseases and releases it in batches.

## Stages

1. **Data generation** prepares and translates the source pairs. Records that share an image stay in the same split.
2. **Validation** checks translated pairs and routes them to acceptance, repair, or human review. The results determine whether the batch can be released.
3. **Offline calibration** (`C1`–`C4`) evaluates the judge, Jev, and planted-error smoke tests on a held-out audited subset whenever models or prompts change, locking `decide()` rules and gate thresholds in `configs/default.yaml`.

The step numbers below are the ones the code and reports use.

### Data generation (steps 1–3)

1. **Source pairs.** English question–answer pairs come from the sources' question templates. Optional synthetic pairs (`1b`, switched on in config) go to train only.
2. **Groups and split.** Images that show the same leaf are grouped across sources, and whole groups go to train, val or test in a 7:2:1 ratio. The split is stored per image, and every QA pair takes its image's split. [Ingestion](ingestion.md) specifies how groups and splits are made; [ADR 0001](../adr/0001-data-ingestion-groups-and-split-ledger.md) records why.
3. **Translation.** Machine translation EN→VI uses the versioned glossary, which maps the canonical crop and disease labels of every source to Vietnamese. It flags `rare_disease`, `low_conf` and `unseen_term`.

Each step records its model, prompt, glossary version and raw output, so a run can be repeated.

### Validation (steps 4–8)

4. **Batch.** A batch holds N pairs, each with its English source and Vietnamese translation, a `pair_id` and the `run_id`.
5. **Pair signals**, computed for every pair:
   - 5.1 Rule checks: a diagnosis answer that differs from the reviewed label, mismatched numbers, leftover English, wrong answer type.
   - 5.2 k LLM judges score the pair and vote.
   - 5.3 Jev reads the image, both texts, the rule flags, the votes and the translation flags, and decides whether to escalate. Visual evidence can escalate a pair but never pass it. Jev requires a valid image and structured verdict output; a missing image or malformed output escalates to `HUMAN` rather than `PASS`.
6. **`decide()`** applies hard rules first, then follows Jev:
   - `PASS` (terminal) when rules are clean, judge votes pass, and Jev does not escalate.
   - `REPAIR` (transient, max 1 retry) when Jev judges the pair fixable: translate once more and return to step 5.
   - `HUMAN` (`pending` until reviewed) for a mandatory flag, a pair still failing after its one repair, a missing image / malformed Jev output, or Jev asking for a person. Human review resolves `pending` to a terminal outcome (`accepted` or `rejected`).
7. **Batch gate.** Automated Phase 1 gates (`7.1`, `7.3`) check batch integrity and consistency; passing them is distinct from final release eligibility. See the table below.
8. **Output.** A batch that passes the gate and satisfies final release requirements goes to release; a blocked batch gets a report by `group_id`. Final release requires `7.6` human audit, per-asset rights, no group spanning two splits, no frozen test image moved, and passing linker metrics and audit ([Ingestion](ingestion.md)).

| Gate | Question | Phase |
|---|---|---|
| 7.1 | Has every English pair from step 4 reached a terminal outcome (`PASS`, `accepted`, or `rejected`)? Reconciles against the original N `pair_id`s so dropped rows cannot pass; any `pending` pair blocks the batch, and `rejected` pairs are not released. | 1 |
| 7.2 | Do English or Vietnamese aliases leak the answer? Zero leaks on the diagnosis slice; ΔPMI as indicator. | 2 |
| 7.3 | Does one English answer always get the same translation, evaluated over release-eligible pairs (`PASS` and human-`accepted`)? | 1 |
| 7.4 | Do English and Vietnamese question templates map one to one? Warning only. | not scheduled |
| 7.5 | Does a text-only model guess Vietnamese answers more easily than English ones, on the same samples? | 2 |
| 7.6 | Error rate of a human-audited sample after repair, with a Wilson interval. Required for release even while done by hand. | not scheduled |
| 7.7 | Do answers need the image? Same question with the correct image versus a shuffled one. | 2 |
| 7.8 | Does any leaf appear in two splits? Blind audit, reported as missed over audited with a 95% interval. | 2 |

The Phase column is when a gate gets automated, not whether release needs it.

## Rules for every stage

- Pipeline configuration defines models, prompts, and thresholds in `configs/default.yaml` and will be validated through typed models in `src/app_config.py` once populated.
- The pipeline caches model calls to reuse results on repeat runs. The canonical cache key hashes the sample and image bytes/hash, provider/model revision, rendered prompt, generation options, glossary version, and rules version, while preserving local run provenance on cache hits.
- Observability uses MLflow tracing: `src/inference/factory.py` wraps caching and call capture, and `src/validation/service.py` publishes non-cached pair traces after `decide()` (5% of `PASS`, 100% of `REPAIR`/`HUMAN`, one run per batch; viewed on Databricks Free or self-hosted via `MLFLOW_TRACKING_URI`), while git remains the source of truth for prompts.
- Each run stores its outputs in a separate folder.

## Infrastructure

The FastAPI app runs locally, with Uvicorn or in a container. The stages exchange data through local files. See the [local development guide](../development/local-development.md).

### Where each part runs

Status: proposed. The code has no MLflow, Databricks or Kaggle dependency yet.

| Part | Runs on | Notes |
|---|---|---|
| Image models: SSCD, DINOv2-B and XFeat for linking | Kaggle GPU, internet off | The local machine submits a job with `kaggle kernels push` and fetches results with `kaggle kernels output`. Weights and wheels are attached beforehand as Kaggle Models or Datasets. The local machine then logs the job's `metrics.json` to MLflow on Databricks Free (`MLFLOW_TRACKING_URI=databricks`). |
| LLM calls: QA generation, translation, judges, Jev | Local machine or a VPS, calling provider APIs | Responses are cached on disk. Each batch is one MLflow run; it traces 5% of pairs and every `REPAIR` and `HUMAN` pair. |
| Steps that need no model | Local CPU | Data layers are Parquet queried with DuckDB, see [Ingestion](ingestion.md#data-layers-and-storage). |
| Split ledger and review queue | PostgreSQL on Neon | See [Ingestion](ingestion.md#data-layers-and-storage). |

Traces, the prompt registry and metrics are all viewed in one Databricks Free workspace through MLflow. Databricks is a view, not the record:

- Prompts still come from `configs/default.yaml` and git.
- `metrics.json` and the linker metrics stay in `data/runs/<run_id>/` and in the release manifest, which are the source of truth.

Pointing `MLFLOW_TRACKING_URI` at a self-hosted MLflow server moves tracking off Databricks with no code change, and past metrics can be logged again from those files.

Open questions, from the [Free Edition limitations](https://docs.databricks.com/aws/en/getting-started/free-edition-limitations):

- Free Edition is for non-commercial use only. Does this project qualify?
- The page caps an account at one workspace but states no user limit. Can the four-person team share one workspace?
- Free Edition has no SLA, and Databricks may delete accounts inactive for a prolonged period, with no period stated. Is that acceptable for the tracking history?

## Module layout (Phase 1)

- `src/generation/service.py` — Stage 1 orchestration: loads the Phase 1 ingestion handoff artifact (local Parquet/JSONL providing `pair_id`, `image_id`, `image_ref`, `group_id`, `split`, `q_en`, `a_en`, `labels`; fails fast on missing or conflicting assignments), translates with glossary via `TextModel`, and writes the run batch.
- `src/validation/service.py` — Stage 2 orchestration: enforces required image and output validation for Jev (`5.3`), runs `rules.py`, judge (`5.2`) and Jev (`5.3`) via `TextModel`, `decision.py`, single-pass repair, `gate.py`, and publishes sampled MLflow traces after `decide()`.
  - `src/validation/rules.py` — pure pair-level rule checks (5.1).
  - `src/validation/decision.py` — pure routing policy (6) into `PASS`, `REPAIR`, or `HUMAN`.
  - `src/validation/gate.py` — batch-level release gate (7), starting with completeness (7.1) and translation consistency (7.3).
- `src/inference/` — `factory.py` builds provider adapters from `llm.py` and wraps every client in `cache.py` (canonical key + cache-hit tracking). Stages depend only on `text_model.py` (`TextModel` and `CallContext`, supporting optional image and cache/trace metadata).
- `src/calibration/` — offline calibration (`service.py`, `metrics.py`; no HTTP router) that reuses `src/validation` parsing and `decision.py` with factory-built clients on `C1`/`C2` to compute `C3` and lock `C4` thresholds, keeping threshold-tuning data separate from the held-out verification set.
- `src/runs/` — endpoints to browse runs, rejected rows, and reports.

Deferred to Phase 2: `src/ingestion/` (source adapters, union-find linker, PostgreSQL split ledger and review queue), synthetic QA generation (`1b`), statistical batch gates (`7.2`, `7.5`, `7.7`, `7.8`), and a review UI. `notebooks/` can call `src/calibration/` for EDA and prompt exploration.
