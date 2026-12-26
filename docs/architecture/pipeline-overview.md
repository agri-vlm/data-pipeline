# Pipeline overview

This pipeline builds an English–Vietnamese visual question answering (VQA) dataset for plant diseases. It releases the dataset in verified batches.

## Phases and stages

| Phase | Work | Output | Specification |
|---|---|---|---|
| 1. English build | Load the primary source, remove duplicate images, group same-leaf photos, score quality, select the QA pairs | Curated English | [Ingestion](ingestion.md) |
| 2. Vietnamese build | Translate Curated English, check each pair, audit each batch, check all batches together | Gold | The stage pages below |

Phase 2 has these stages. The code and the reports use the step numbers. The [diagram](hld.excalidraw.svg) has its own numbers.

Each stage page describes the design, not the code. `TBD` marks an open decision. The pages tell what each check compares. The threshold values go in the [configuration](#configuration), not in the pages.

| Diagram | Stage | Steps | Output |
|---|---|---|---|
| 3.1–3.5 | [Calibration](calibration.md) | `C1`–`C4` | Locked configuration with a `policy_version` |
| 4.1–4.2 | [Translation](translation.md) | `1`–`3` | Full artifact of `TranslatedPair` rows |
| 4.3–4.6 | [Validation](validation.md) | `4`–`6` | `PairVerdict` |
| 4.7–4.10 | [Batch gate](batch-gate.md) | `7` | Batch report |
| 5.1 | [Release](release.md) | `8` | Gold |

The linker thresholds have a separate calibration. See [Linking](ingestion.md#linking).

## Rules for every stage

| Rule | Status | Content |
|---|---|---|
| Records | Design | Each step records its model, prompt, glossary version, and raw output. |
| Run isolation | Design | Each run writes to its own folder, `data/runs/<run_id>/`. |
| Prompts | Design | Git is the source of truth for prompts. |
| Model cache | Calibration only | `inference/cached_model.py` keeps each response on disk, so a repeated call is not paid again. A cache hit keeps the tokens and latency of the paid call. |
| Image cache | Planned | Silver keeps image embeddings and match results in a separate cache. |
| Traces | Planned | Each call, cache hit, retry, review, and gate event goes to a local log. Each event has a `run_id`, `batch_id`, `pair_id`, and `call_id`. |
| MLflow export | Planned | `backend/src/inference/` records the call metadata. `backend/src/validation/service.py` publishes the pair traces after `decide()`, with one MLflow run for each batch. |

MLflow gets a sample of the `PASS` traces and all the `REPAIR` and `HUMAN` traces. It does not get traces from the cache.

The model cache key is a hash of these items:

1. Provider and model
2. Model inference settings
3. Request: instructions, messages, and output schema
4. Replicate, so that equal judges do not share a vote

### Configuration

The API and calibration CLI share `backend/configs/default.yaml`. Both use `load_pipeline_config()` in `backend/src/app_config.py` to read the file into a typed `PipelineConfig`. Paths in YAML start from the folder that contains the file.

Set `PIPELINE_CONFIG_PATH` to select another file. The calibration CLI also accepts `--config` for one command. Keep API keys in the environment or `.env`.

The app validates the file at startup. The app does not start if a section is unknown or a value is not valid.

| Section | Content |
|---|---|
| `app` | API title, log level and output directory |
| `providers` | Connection and shared settings of each provider |
| `models` | Model of each role, and the settings that override the provider settings |
| `question_table` | Column names of the question table export |
| `glossary` | CSV path relative to the YAML file and glossary version |
| `translation` | Joined English Parquet path, column overrides, policy version and model instructions |
| `translation_rules` | English words, the minimum word count and diagnosis question types |
| `validation` | Judge roles, judge prompt, pass rule and policy version |
| `calibration` | Candidate models and prices, baseline, sample plan and thresholds |

To add a section, add a model to the module that uses it and a field to `PipelineConfig`.

## Infrastructure

Status: proposed. The app runs locally with Uvicorn or in one Docker container. The code does not connect to MLflow, Databricks, Kaggle, or Docker Compose yet. See the [local development guide](../development/local-development.md).

| Part | Local default | Cloud candidate | Notes |
|---|---|---|---|
| FastAPI pipeline orchestrator | Local CPU (Docker Compose planned) | VPS | Stages share on-disk caches and exchange Parquet and JSONL files. |
| Image models for [linking](ingestion.md#linking) | Local CPU on small samples | Cloud GPU, such as a Kaggle GPU with the internet off | Attach the weights to an offline GPU job as datasets or models. Log `metrics.json` back locally. |
| LLM calls (generation, translation, judges) | Local machine that calls the provider APIs | VPS | See the model cache and MLflow rules above. |
| Data steps without a model | Local CPU | — | DuckDB queries the Parquet [data layers](ingestion.md#data-layers-and-storage). |
| Split ledger and review queue | Local PostgreSQL | Neon | All runs share this [state](ingestion.md#data-layers-and-storage). |
| Tracking (traces, metrics) | Local MLflow or Databricks Free | Self-hosted MLflow | Change `MLFLOW_TRACKING_URI` to switch. The code does not change. |

Databricks Free is only a view of the data. Prompts stay in git. `metrics.json` and the linker metrics stay in `data/runs/<run_id>/` and in the release manifest.

Open questions from the [Databricks Free Edition limitations](https://docs.databricks.com/aws/en/getting-started/free-edition-limitations):

- **License:** Free Edition is for non-commercial use only. Does the project qualify?
- **Access:** An account has one workspace, and no user limit is given. Can the team of four share it?
- **Data loss:** There is no SLA, and Databricks can delete an inactive account. Is this risk acceptable for the tracking history?

## Module layout

The API supports local runs with one worker.

| Module in `backend/src/` | Responsibility | Status |
|---|---|---|
| `main.py` | Loads the configuration and mounts the routers under `/api/v1`. `/health` stays outside the version because probes must not change with the API. | Done |
| `inference/model_factory.py` | Builds one shared client for each provider and one Pydantic AI model for each role. The lifespan keeps them in `app.state.providers` and `app.state.models`, and closes the clients at shutdown. | OpenAI only |
| `ingestion/source_definition.py` | Declares a source and loads its YAML file. | Done |
| `ingestion/source_reader.py` | Reads the tables and images of a declared source. | Done |
| `ingestion/bronze_store.py` | Declares the record columns. Stores images by content hash and one snapshot for each source revision. | Done |
| `ingestion/curated_pair.py` | Maps selected Curated English Parquet rows to curated pairs for translation. | Done |
| `ingestion/service.py` | Ingests one declared source into Bronze. | Done, no endpoint |
| `translation/question_table.py` | Exports the unique `train` questions with their counts to a CSV file for translators. Writes a manifest that names the source release. | Export only, no import |
| `translation/service.py` | Checks assignments and matches glossary terms in each field. Translates with the glossary and writes each attempt to the full artifact. | Batch and repair endpoint |
| `validation/service.py` | Checks translations, gathers judge votes, and runs optional repair. | Pair validation |
| `validation/rules.py` | Checks one English text and its translation (`5.1`). `check_translation()` returns a list of flags, each with the rule and its details. | Numbers, leftover English and possible added labels |
| `validation/decision.py` | Selects `PASS`, `REPAIR`, or `HUMAN` (`6`). | Planned |
| `validation/gate.py` | Does the batch checks (`7`). | Planned |
| `calibration/` | Runs `C1` to `C4` through the [CLI and API](calibration.md#commands). Both use the translation and validation services. | Done, except the text-only check and the reference gap |
| `inference/cached_model.py` | Pays for each identical model call once and records its tokens and latency. | Used by calibration |
| `datasets/` | Imports a joined Parquet file. Previews and saves samples by group. | Done |
| `pipeline/` | Reports available workflows and the active policy version. | Done |
| `runs/` | Runs translation and validation in chunks. Stores checkpoints, counts and per-pair verdicts. | Dry run and production |

`rules.py` has a known false alarm: a number in words that becomes a digit in the translation.

These parts have no module yet:

1. Linker, split ledger, and review queue
2. Phase 1 curation jobs
3. Generation of [more QA pairs](ingestion.md#more-qa-pairs)
4. Blind audit, text-only check, and monitoring in the batch gate
5. Release (step `8`)
6. Review UI connected to the API

`backend/notebooks/` will import from `backend/src/` for data exploration and prompt trials.
