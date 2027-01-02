# Pipeline overview

This pipeline builds an English–Vietnamese visual question answering (VQA) dataset for plant diseases. It releases the dataset in verified batches.

## Phases and stages

| Phase | Work | Output | Specification |
|---|---|---|---|
| 1. English build | Load the primary source, remove duplicate images, group same-leaf photos, score quality, select the QA pairs | Curated English | [Ingestion](ingestion.md) |
| 2. Vietnamese build | Translate Curated English, check each pair, audit each batch, check all batches together | Gold | The stage pages below |

Phase 2 has these stages. The numbers in the first column are the box numbers of the [diagram](hld.excalidraw.svg). The code and the reports use names, not numbers.

Each stage page describes the design and states what the code does now. [Requirements](requirements.md) lists the status of each capability. `TBD` marks an open decision. The pages tell what each check compares. The threshold values go in the [configuration](#configuration), not in the pages.

| Diagram | Stage | Output |
|---|---|---|
| 3.1–3.5 | [Calibration](calibration.md) | Locked configuration with a `policy_version` |
| 4.1–4.2 | [Translation](translation.md) | Full artifact of `TranslatedPair` rows |
| 4.3–4.6 | [Validation](validation.md) | `PairVerdict` |
| 4.7–4.10 | [Batch gate](batch-gate.md) | Batch report |
| 5.1 | [Release](release.md) | Gold |

The linker thresholds have a separate calibration. See [Linking](ingestion.md#linking).

## Rules for every stage

| Rule | Status | Content |
|---|---|---|
| Records | Translation and validation, without the raw output | Each step records its model, prompt, glossary version, and raw output. |
| Run isolation | Done | Each run writes to its own [run folder](#run-folders). |
| Prompts | Implemented | Base prompts start from YAML in git; the console versions, compares, and activates prompt revisions in `<app.data_dir>/prompts/` without a restart. |
| Model cache | Calibration and batch runs | `inference/cached_model.py` keeps each response on disk, so a repeated call is not paid again. A cache hit keeps the tokens and latency of the paid call. |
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

Set `PIPELINE_CONFIG_PATH` to select another file. The calibration CLI also accepts `--config` for one command. Keep API keys in the environment or in `.env`.

The app validates the file at startup. The app does not start if a section is unknown or a value is not valid.

| Section | Content |
|---|---|
| `app` | API title, log level and output directory (`app.data_dir`) |
| `providers` | Connection and shared settings of each provider |
| `models` | Default model of each role, and the settings that override the provider settings |
| `model_options` | Models that the console offers for each role. Each entry has the same fields as a model of a role. |
| `prices` | Input and output price of a model in USD for one million tokens. Optional `batch_input_price` and `batch_output_price` set the price of a batch request; without them a batch request costs `provider_batches.price_ratio` times the live price. It has priority over the price of a calibration candidate. |
| `question_table` | Column names of the question table export |
| `glossary` | CSV path relative to the YAML file and glossary version |
| `translation` | Joined English Parquet path, column overrides, policy version and model instructions |
| `translation_rules` | English words, the minimum word count and diagnosis question types |
| `validation` | Judge roles, judge prompt, pass rule and policy version |
| `review_priorities` | Queue priority for blocking flags, failed repairs and judge issues |
| `provider_batches` | Batch delivery: `price_ratio` (part of the live price that a batch request costs) and `poll_seconds` (wait between two status checks of a provider batch) |
| `calibration` | Candidate models and prices, baseline, sample plan and thresholds |

To add a section, add a model to the module that uses it and a field to `PipelineConfig`.

### Model choices

On the console, you choose a model from `model_options` for the translation role and for each judge role. A choice replaces the model of that role in `models`. It applies without a restart.

`SettingsService` in `backend/src/settings/service.py` does a save in this order:

1. Build a new `PipelineRuntime` with the active prompt overrides. Refuse the save if the models are not valid.
2. Refuse the save if a run is active.
3. Write the choices to `<app.data_dir>/settings/model-choices.json` and clear any console-activated production policy in `<app.data_dir>/prompts/active.json`.
4. Use the new runtime for new requests. The clients of the old runtime stay open until shutdown, because a request can still use them.

The file holds only the name of the chosen option for each role. At startup, the API applies the choices over the YAML file. If a role or an option is no longer in the YAML file, the API logs a warning and uses the model in `models`.

The calibration CLI does not read the choices.

### Prompts and production policy

The console versions translation and validation prompts independently and activates them without a restart.
Files live under `<app.data_dir>/prompts/`:

- `registry.json` stores immutable numbered versions (`v1`, `v2`, ...) keyed by prompt family (`translation` or `validation`) and the SHA-256 of the stripped prompt text. Discovery automatically registers prompts from the YAML file, past API run policies, calibration runs, and `locked.yaml` files. Version numbers stay stable while `registry.json` stays intact.
- `active.json` stores the active prompt hashes and any console-activated `active_locked_run_id`.

`backend/src/prompts/resolve.py` resolves the runtime configuration in this precedence order:

1. A verified console-activated `locked.yaml` (wins over both `model-choices.json` and prompt overrides).
2. Active prompt overrides in `prompts/active.json` combined with `settings/model-choices.json`.
3. The defaults in the pipeline YAML file.

Switching to a prompt other than the locked prompt, or saving model choices in Settings, turns console production off immediately. To return to the YAML prompts, select the version marked `YAML` on the **Prompts** screen, or delete `prompts/active.json` while the API is stopped.
If `registry.json` or `active.json` is corrupt on disk, the API moves the file aside to `<name>.corrupt-<timestamp>` instead of silently overwriting saved prompts.

Calibration metrics are attributed separately per prompt family across `refine`, `grid`, and held-out `final` phases, alongside per-run API metrics.

## Infrastructure

Status: proposed. The app runs locally with Uvicorn or in one Docker container. The code does not connect to MLflow, Databricks, Kaggle, or Docker Compose yet. See the [local development guide](../development/local-development.md).

| Part | Local default | Cloud candidate | Notes |
|---|---|---|---|
| FastAPI pipeline orchestrator | Local CPU (Docker Compose planned) | VPS | Stages share on-disk caches and exchange Parquet and JSONL files. |
| Image models for [linking](ingestion.md#linking) | Local CPU on small samples | Cloud GPU, such as a Kaggle GPU with the internet off | Attach the weights to an offline GPU job as datasets or models. Log `metrics.json` back locally. |
| LLM calls (generation, translation, judges) | Local machine that calls the provider APIs | VPS | See the model cache and MLflow rules above. |
| Data steps without a model | Local CPU | — | DuckDB queries the Parquet [data layers](ingestion.md#data-layers-and-storage). |
| Review queue and planned split ledger | Local PostgreSQL | Neon | API runs share the [queue](validation.md#human-review). |
| Tracking (traces, metrics) | Local MLflow or Databricks Free | Self-hosted MLflow | Change `MLFLOW_TRACKING_URI` to switch. The code does not change. |

Databricks Free is only a view of the data. Base prompts stay in git; console revisions and activation state stay in `<app.data_dir>/prompts/`. `metrics.json` and the linker metrics stay in the [run folder](#run-folders) and in the release manifest.

Open questions from the [Databricks Free Edition limitations](https://docs.databricks.com/aws/en/getting-started/free-edition-limitations):

- **License:** Free Edition is for non-commercial use only. Does the project qualify?
- **Access:** An account has one workspace, and no user limit is given. Can the team of four share it?
- **Data loss:** There is no SLA, and Databricks can delete an inactive account. Is this risk acceptable for the tracking history?

## Datasets and selections

The console separates [raw sources](raw-data-ingestion.md) from curated datasets.
Bronze stores original files before profiling. Silver can join independently versioned QA and metadata tables.
Each run records the input revisions and join columns, applies mappings and separates rejected rows.
The operator can publish accepted rows with a licence and confirmed rights.
The curated importer validates both Silver exports and direct Parquet imports. Only curated datasets enter selection.

The API stores these files in `<app.data_dir>/datasets/`:

| File | Content |
|---|---|
| `<dataset_id>.parquet` | Snapshot of the imported file. The `dataset_id` is the SHA-256 of its bytes. |
| `<dataset_id>.name` | Name of the dataset |
| `<dataset_id>.deleted` | Marker of a deleted dataset. The other files stay on disk. |
| `<selection_id>.json` | Confirmed selection: criteria, column mapping and ordered pair IDs. The `selection_id` is the SHA-256 of this file. |

- **Name:** The `name` parameter of the import request gives the name. The console sends the file name without `.parquet`. A new import of the same content with a different name replaces it. Without a name, the summary gives `null`. `PATCH /datasets/{dataset_id}` renames a dataset without touching its snapshot.
- **Checks:** The import rejects duplicate pair IDs, a group in more than one split, and an image with inconsistent metadata. Each read compares the file with its SHA-256.
- **Counts:** `distribution` in the dataset summary gives the number of pairs for each crop, disease, question type and split. It includes `held` pairs. A selection never includes them.
- **First pairs:** `sample_pairs` gives the first three pairs, in the order of their IDs. The console shows them on the card of the source.
- **Delete:** `DELETE /datasets/{dataset_id}` hides the dataset. It writes the marker under the exclusive `datasets/.lock` and keeps the files on disk. The dataset disappears from the console. Its pairs and its rename return `404`. A new run, a new selection and the first step of a new calibration run on it return `409`. The runs and calibration runs that used it keep working, because their readers open the snapshot file directly. An import of the same bytes clears the marker and brings the dataset back with its name.
- **Cleanup:** `python -m src.datasets cleanup` in `backend/` removes the files of each deleted dataset that no run references. It runs under the exclusive lock. It keeps a dataset that an API run or a calibration run references, and lists the run names as the reason. An unreadable run record keeps every deleted dataset, because it can hide a reference. It removes the selections, the name, the snapshot and the marker last, so an interrupted cleanup leaves the dataset hidden and a rerun finishes it.

Dataset writers coordinate through `datasets/.lock`. Imports, renames, selection saves, run starts and calibration requests hold a shared lock. Dataset deletion and the cleanup hold the exclusive lock. The lock lives in `backend/src/file_lock.py`; the delete and cleanup workflows live in `backend/src/datasets/service.py`.

## API runs

An API run translates and validates one confirmed selection. Its `mode` is `dry_run` or `production`. The console calls a `dry_run` a trial run, because it calls the real models and costs money. Production requires an [active policy](calibration.md#active-policy).

The start request takes a `delivery`. `live` (the default) sends each model request as it comes. `batch` sends the requests of a chunk together in one provider batch per model and waits for the provider. Batch delivery needs a batch API on every model of the run. `GET /pipeline/config` reports this as `capabilities.batch_delivery`. Calibration always uses live delivery.

The run divides the selection into chunks of `processing_size` pairs. It translates and validates one chunk before it starts the next chunk.

The run summary contains these fields:

| Field | Content |
|---|---|
| `run_id`, `selection_id`, `mode` | Values from the start request |
| `delivery` | `live` or `batch`, from the start request |
| `dataset_id` | Dataset of the selection |
| `processing_size` | Maximum number of pairs in a chunk |
| `started_at` | Time of the first start, in UTC. A resume does not change it. |
| `status` | `running`, `completed`, `failed` or `cancelled` |
| `total_pairs`, `translated`, `validated` | Pairs in the selection, and pairs in the chunks that completed each stage |
| `counts_by_status` | Number of validated pairs for each [verdict status](validation.md#routes) |
| `usage` | Input tokens, output tokens, estimated cost and last quota error of each model. It is `null` for a run from before the API counted tokens. |
| `pending_batches` | While a batch run runs: the number of provider batches that still wait for a result, the creation time of the oldest, and its phase (`in_progress` or `canceling`). `null` for a live run and for a run that is not running. |
| `policy_version` | Active policy at the start, or `null` |
| `error` | Reason for a failure |

The estimated cost uses the price of the model in the `prices` section. Without this price, it uses `input_price` and `output_price` of the same model in the [calibration](calibration.md) candidates. `cost_usd` is `null` when the model has no price. The estimate ignores cached-token discounts, and it does not include calibration calls. For a batch run, the cost uses `batch_input_price` and `batch_output_price` of the model, or `provider_batches.price_ratio` times the live price when the model has no batch prices.

### Run folders

| Work | Folder |
|---|---|
| API run | `<app.data_dir>/api-runs/<mode>/<run_id>/` |
| Direct request to `/translation` or `/validation` | `<app.data_dir>/runs/<run_id>/` |
| Calibration | `<app.data_dir>/calibration/<run_id>/`, with the [calibration files](calibration.md#commands) |

The first two folders contain `translations.jsonl`, `validations.jsonl` and one policy file for each stage. A batch run folder also holds `provider-batches.jsonl` (the saved handles of its provider batches) and `responses.jsonl` (the cached responses). Each policy file pins the settings of its stage. An API run folder also holds `gate-reports/<gate_run_id>.json`, one atomic file per batch gate run. The batch gate and its report are described in [Batch gate](batch-gate.md#batch-report).

The checkpoint of an API run is `<app.data_dir>/api-runs/<run_id>.json`. A lock file beside it permits only one active execution. A run ID is unique across the two modes.

### Resume and cancel

- A cancellation or an API shutdown stops the run after the current chunk.
- If the process stops during a run, the API reports the run as `failed`.
- A failed or cancelled run can resume. A completed run cannot.
- A resume starts at the first chunk that is not validated. It reuses the saved translations and verdicts of that chunk.
- A resume requires the same selection, dataset and active policy version. The pinned stage settings must also be the same.
- Use one API worker. Only the worker that started a run can cancel it.
- For a batch run, a cancellation also cancels the pending provider batches and keeps the completed results. An API shutdown leaves the provider batches running at the provider, and a resume collects them. See [Batch delivery](#batch-delivery).

### Batch delivery

Batch delivery sends the model requests of one chunk together, in one provider batch per model, and waits for the provider. The provider answers hours later, at a lower price. The run saves each batch handle in `provider-batches.jsonl` in its run folder, so a resume collects the same batches instead of sending new requests. `inference/wave.py` starts the calls of a chunk together; `inference/provider_batches.py` encodes them, saves the handles, polls the provider and collects the results.

The price of a batch request comes from `batch_input_price` and `batch_output_price` on the model in `prices`. Without them, it is `provider_batches.price_ratio` times the live price. `provider_batches.poll_seconds` sets the wait between two status checks.

- **Start:** The API refuses a batch run before it sends anything when a role model has no batch API, or when its settings are not valid for a batch (a dry-run encode per model). It never falls back to live delivery.
- **Cancel:** A cancellation stops the run and cancels the provider batches that still wait. Completed results are kept. A batch that answers `canceling` keeps its handle, so a resume can still collect its results. The cancel also works on a failed batch run that still has pending provider batches. When the provider does not confirm a cancel, the run stays failed with an error text, and a second cancel retries the unconfirmed batches. When every saved batch had already ended, the cancel changes nothing.
- **Shutdown:** An API shutdown stops the local polling but leaves the provider batches running at the provider. After a restart, a resume collects the same batches.
- **Crash window:** If the process dies during the creation of a provider batch, before the handle is saved, a resume can send a new batch for the same requests. The window is small, but it can double the cost of those requests.
- **File retention:** `openai_store: false` does not apply to the input and output files of the Batch API. The library deletes an input file only when the same process created it and collected the result. After a crash, files can stay at the provider. Delete them in the provider dashboard.

## Module layout

The API supports local runs with one worker. See [Resume and cancel](#resume-and-cancel).

| Module in `backend/src/` | Responsibility | Status |
|---|---|---|
| `main.py` | Loads the configuration, builds the services and mounts the routers under `/api/v1`. `/health` stays outside the version because probes must not change with the API. | Done |
| `inference/model_factory.py` | Builds one shared client for each provider and one Pydantic AI model for each role. The calibration candidates share the clients. | OpenAI only |
| `ingestion/source_definition.py` | Declares a source and loads its YAML file. | Done |
| `ingestion/source_reader.py` | Reads the tables and images of a declared source. | Done |
| `ingestion/bronze_store.py` | Declares the record columns. Stores images by content hash and one snapshot for each source revision. | Done |
| `ingestion/curated_pair.py` | Maps selected Curated English Parquet rows to curated pairs for translation. | Done |
| `ingestion/service.py` | Ingests one declared source into Bronze. | Done |
| `ingestion/source_service.py` | Registers staged files, publishes Bronze revisions and runs optional image checks. | Local API |
| `ingestion/profiler.py` | Inspects one table and suggests mappings. | Local API |
| `ingestion/silver.py` | Maps, normalizes and joins QA and metadata tables; separates usable and quarantine rows. | Local API |
| `ingestion/silver_store.py` | Saves completed Silver runs and their publication records. | Local API |
| `ingestion/store.py` | Stages local source files and persists the console's revision state. | Local API |
| `ingestion/archive.py` | Validates ZIP members before reading source images. | Local API |
| `ingestion/silver_service.py` | Applies mappings, joins metadata, stores quarantine results and publishes eligible rows through the curated importer. | Local API |
| `translation/question_table.py` | Exports the unique `train` questions with their counts to a CSV file for translators. Writes a manifest that names the source release. | Export only, no import |
| `translation/service.py` | Checks assignments and matches glossary terms in each field. Translates with the glossary and writes each attempt to the full artifact. | Batch and repair endpoint |
| `validation/service.py` | Checks translations, gathers judge votes, and runs optional repair. | Pair validation |
| `validation/rules.py` | Checks one translated pair. `check_pair()` returns a list of flags, each with the rule, its details, severity and field. | Done |
| `validation/decision.py` | Selects `PASS`, `REPAIR`, or `HUMAN`. | Done |
| `reviews/` | Saves decisions and revised text in PostgreSQL. Checks translations before acceptance. `ReviewService` applies saved decisions to counts and pairs on read. Checkpoints keep the automated counts. | Trial and production runs |
| `validation/gate.py` | Does the deterministic batch checks (one result for each pair, same English source, checked text unchanged, no incorrect merges), asks `audits/` for the error rate checks, and saves the batch report under the run lock. | Done, except the language bias checks |
| `audits/` | Draws the [blind audit](batch-gate.md#blind-audit) sample of a run, gives each grader their next pair, saves the grades in PostgreSQL and calculates the two error rate checks. | Trial and production runs |
| `statistics.py` | Calculates rates, the Wilson and hypergeometric bounds and the rater agreement. | Used by calibration and the blind audit |
| `calibration/` | Runs `C1` to `C4` through the [CLI and API](calibration.md#commands). Both use the translation and validation services. | Done, except the comparison without two judges, the text-only check and the reference gap |
| `inference/metered_model.py` | Adds up the tokens and the estimated cost of each model in one API run. | Used by API runs |
| `inference/provider_batches.py` | Sends the requests of a batch run in provider batches, saves the handles in the run folder, and collects or cancels them. | Used by batch runs |
| `inference/wave.py` | Runs the calls of one chunk one after another for live delivery, or together for batch delivery. | Used by API runs |
| `inference/model_catalog.py` | Asks each provider if the configured models are available. | Used by the dashboard |
| `inference/cached_model.py` | Pays for each identical model call once and records its tokens and latency. | Used by calibration and batch runs |
| `datasets/` | Imports a joined Parquet file. Previews and saves [selections](#datasets-and-selections) by group. | Done |
| `pipeline/` | Reports available workflows and the active policy version. `runtime.py` builds a `PipelineRuntime` from the models, keeps the current one at `app.state.runtimes.current` and closes all clients at shutdown. | Done |
| `prompts/` | Versions translation and validation prompts, attributes separated calibration and API run metrics, and activates verified production policies live. | Done |
| `settings/` | Reads and saves the [model choices](#model-choices). | Done |
| `runs/` | Does translation and validation in chunks as [API runs](#api-runs). `RunService` owns the list, detail and pair reads. Stores checkpoints, counts and per-pair verdicts. | Trial run and production |

`rules.py` has a known false alarm: a number in words that becomes a digit in the translation.

[Requirements](requirements.md) lists the planned parts.

`backend/notebooks/` will import from `backend/src/` for data exploration and prompt trials.
