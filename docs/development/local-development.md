# Local development

## Setup

The Python project lives in `backend/`. Run the commands on this page from that folder unless a section says otherwise.

1. Install [uv](https://docs.astral.sh/uv/). It installs Python 3.12 from `.python-version` when missing.
2. Run `uv sync`, then `uv run pre-commit install` to install the pre-commit, commit-msg and pre-push hooks.
3. Copy `.env.example` to `.env`.

## Settings

Edit `configs/default.yaml` for both the API and the calibration CLI. Set the API title, log level and output directory under `app`. The same file holds the models, prompts, input paths, column names and thresholds.

- Paths in YAML start from the folder that contains the file. Leave `app.data_dir` commented to keep existing runs under `PIPELINE_DATA_DIR`. The fallback is `data/` in the working directory. Input paths are independent of `app.data_dir`.
- Keep `OPENAI_API_KEY` in the environment or `.env`. Set `PIPELINE_CONFIG_PATH` in the environment or `.env` to select another YAML file.
- The CLI option `--config PATH` selects a file for one command. It takes precedence over `PIPELINE_CONFIG_PATH`.
- Each omitted `app` field falls back to its environment setting. These settings are `APP_TITLE`, `LOG_LEVEL` and `PIPELINE_DATA_DIR`. A relative `PIPELINE_DATA_DIR` starts from the working directory.
- `provider_batches` sets `price_ratio` (the part of the live price that a batch request costs) and `poll_seconds` (the wait between two status checks of a provider batch). A model in `prices` can set `batch_input_price` and `batch_output_price` to override the ratio for that model.

The API reads the file at startup. Restart it after changes to the file. An unknown section or invalid value stops startup with the location of the error.

### Use an OpenAI model

To choose another model without a restart, use the [Settings screen](#choose-the-models-on-the-console). To set the default model of a role:

1. Set `OPENAI_API_KEY` in `.env`. Never commit the key.
2. Add the role under `models` in the pipeline config, as the comment at the top of `configs/default.yaml` shows. `settings` takes the Pydantic AI setting names, such as `thinking` or `openai_service_tier`; a misspelled name stops startup.

The app stops at startup when a role uses OpenAI and the key is missing. It does not call OpenAI at startup, so a wrong key or model name fails on the first request. A wrong setting value also fails on the first request. `openai_store: false` under `providers` asks OpenAI not to store responses; keep it when you write another config file. When the provider sets `base_url`, the key is sent to that address.

OpenAI is the only supported provider; any other stops startup.

## Everyday commands

| Command | Does |
|---|---|
| `uv run uvicorn src.main:app --reload` | Serve the app at `http://localhost:8000`; feature endpoints under `/api/v1`, API docs at `/docs` |
| `uv run pre-commit run --all-files` | Hygiene checks, Ruff fix and format on every tracked file |
| `uv run pytest` | Run the tests. Pytest skips the PostgreSQL and browser tests when their setup is missing. For the full suite, see [Test the console offline](#test-the-console-offline) |

## Export the question table

Translators review each unique training question once instead of every pair. The source is an English question and answer file in CSV; `question_table` in `configs/default.yaml` names its columns and those of the exported table. Replace the two placeholders and run:

```bash
mkdir -p data/runs/question-table
uv run python - <source.csv> <release-id> data/runs/question-table <<'PYTHON'
import sys
from pathlib import Path

from src.app_config import load_pipeline_config
from src.translation.question_table import export_question_table

source_path, release_id, output_directory = sys.argv[1:]
settings = load_pipeline_config().question_table
if settings is None:
    sys.exit("question_table is missing from the pipeline config")
export_question_table(Path(source_path), release_id, Path(output_directory), settings)
PYTHON
```

- `questions.csv` lists the most frequent questions first. Translators fill in the empty `question_vi` column and save the file as UTF-8 CSV.
- `manifest.json` records the release ID, the SHA-256 of the source file, and the counts.

The export refuses to run when either file is already there, so filled-in translations are never overwritten. Use a new directory for each export.

## Run calibration

[Calibration](../architecture/calibration.md) chooses the models and locks the configuration. It calls paid models.

1. Set `OPENAI_API_KEY` in `.env`. The command uses its candidates, not the models that you choose on the console.
2. Copy `configs/default.yaml` to a new file, such as `configs/pilot.yaml`.
3. Set `translation.source`, `glossary.path` and `validation.images_root` in the copy. Uncomment `calibration` and set the candidates, prices and thresholds. Calibration uses its own candidates, so you can leave `models` empty.
4. Run `refine`. Grade the sheet that the command names, then run the same command again.
5. If the round fails, change the prompts and run `refine` again.
6. Run `grid` in the same way, then `final`.

```bash
export PIPELINE_CONFIG_PATH=configs/pilot.yaml
uv run python -m src.calibration refine --run-id pilot-1
uv run python -m src.calibration grid --run-id pilot-1
uv run python -m src.calibration final --run-id pilot-1
```

- Read `<app.data_dir>/calibration/<run_id>/report.md` for the results.
- In a sheet, write `yes` or `no` in `has_error`. Do not change other columns, except `note`.
- Run one command at a time for one run.
- If a provider call fails, run the command again. Saved responses are not paid again.
- A change of the settings, rules, glossary, or source data needs a new run ID.

## Run the curation

[Phase 1 curation](../architecture/ingestion.md#phase-1-curation-bronze--curated-english) selects the English pairs of one source. The steps `link`, `score` and `check` need a GPU for a full source.

1. Install the image models: `uv sync --group curation`.
2. Copy `configs/default.yaml` to a local file and set `curation.source` in the copy. Do not commit the name of the source.
3. Put `train.parquet`, `val.parquet` and `test.parquet` in `raw/data/` under `curation.work_dir`, and the images in `raw/images/`.
4. Run all steps, or name the steps to run:

```bash
uv run --group curation python -m src.curation all --config configs/curation.local.yaml
uv run --group curation python -m src.curation split select export --config configs/curation.local.yaml
```

The checks write `release/gates_report.json`. The command stops with an error when a check fails. For a trial run, set `sample.classes` to a small number. `check --skip-leakage` runs without a GPU, but the build then counts as failed.

To reuse the match scores of an earlier run, set `runtime.prior_scores_dir`. The run refuses scores from other matcher settings.

## Ingest a source

Use the [console](#upload-a-raw-source) or declare a [source](../architecture/ingestion.md#sources) in YAML.
For QA without images, set `qa_only: true` and map `question_text` and `answer`. Omit `images` and `image_source`.

Keep YAML files in the git-ignored `data/sources/`. This one, `data/sources/field_photos.yaml`, reads a CSV file of field photos and its image folder:

```yaml
name: field_photos
revision: "2026-01-15"  # quoted, or YAML reads it as a date
license: CC-BY-4.0
root: data/sources/field_photos
tables:
  - path: photos.csv
images:
  - images/*
columns:
  image_id: file
  crop: crop
  disease: disease
  group_key: leaf_id
  captured_at: captured_at
required_values: [image_id, crop, disease, group_key, captured_at]
```

Ingest it into `data/bronze/`; the command prints the manifest path:

```bash
uv run python - data/sources/field_photos.yaml <<'PYTHON'
import sys
from pathlib import Path

from src.app_config import load_pipeline_config
from src.ingestion.bronze_store import BronzeStore
from src.ingestion.source_definition import load_source_definition
from src.ingestion.service import IngestionService

definition = load_source_definition(Path(sys.argv[1]))
service = IngestionService(BronzeStore(load_pipeline_config().app.data_dir / "bronze"))
print(service.ingest(definition))
PYTHON
```

Rerunning the same revision returns the stored manifest. Changed inputs need a new revision.

## Frontend

The review console uses plain HTML, CSS and JavaScript. Start it from the repository root.

```bash
npm --prefix frontend run dev
```

On port 5173, the console calls the local API on port 8000. The API allows requests from `http://127.0.0.1:5173` and `http://localhost:5173`.
On other ports, the console uses its own origin. Configure the reverse proxy to forward `/health` and `/api/` to the API.
Keep both services on the local machine. The API has no login. Trial runs, calibration and production can all incur model charges.

To run calibration from the console, complete steps 1 to 3 of [Run calibration](#run-calibration).
Start the API from `backend/` with the same configuration you would use for the CLI.

```bash
PIPELINE_CONFIG_PATH=configs/pilot.yaml uv run uvicorn src.main:app
```

### Upload a raw source

1. Open [Sources](http://127.0.0.1:5173/#/sources) and select **Add raw source**.
2. Select one or more CSV, Parquet, JSON, JSONL, JPEG, PNG, WebP or image ZIP files.
3. Check the name and revision. Add provenance, a licence or a training restriction if applicable.
4. Select **Ingest to Bronze**. The explorer shows each table separately, including any unreadable files.
5. For QA data, select the QA table. Map at least `question_text` and `answer`.
6. Optionally choose a metadata source and table. Select one join column per table.
7. Select **Build Silver**. Inspect the accepted rows and quarantine reasons.
8. Use **Remap** to change the mapping and build another result from the same files.
9. Supply a licence and confirm usage rights. Select **Publish curated dataset** and then **Open in Sources**.

If metadata arrives later, ingest it as a separate source, such as `plantdoc_metadata/v1`.
Return to **Sources** and select **Explore** on the original QA revision, such as `plantdoc_qa/v1`.
Choose `plantdoc_metadata/v1` as the metadata source. Select its table and map the label columns.
For example, join `image_id` in the QA table to `filename` in the metadata table when the values match.
Each key must identify at most one metadata row. Several questions can refer to the same image.
To try newer labels, select `plantdoc_metadata/v2` and build Silver again. The earlier result still refers to `v1`.

Select **Edit** on a raw source to change its licence, provenance or notes after publication.
The Bronze manifest keeps the original values. Select **Delete** to remove the source, its Bronze snapshot and its Silver results.
The API refuses the delete when a published dataset, a cross-source Silver join or another source's image reference blocks it.

Publication requires QA and image IDs, question categories, labels, split groups and splits.
Map `split_group_id` to an existing split group. A leaf identifier alone does not establish a split group.
For photos alone, stop after step 4. You can select **Verify** in **Sources** to check image headers and hashes.
A failed check leaves Bronze intact. Use **Manifest** to inspect a revision or **Explore** to reopen its tables and results.

The [raw ingestion API](../architecture/raw-data-ingestion.md#workflow-and-api) stores files under `<app.data_dir>`.
Keep uploads in `staging/` until Bronze commits the revision. The registry lives in `sources/registry/`.
The explorer reads published originals from `bronze/sources/<name>/<revision>/raw/`.
Each `silver/<name>/<revision>/<run_id>/` contains `records.parquet`, `quarantine.parquet` and `result.json`.

### Import and select a sample

1. Open [Sources](http://127.0.0.1:5173/#/sources). Select the **Import Parquet** card and choose one joined Curated English file. The import starts immediately. The file needs the columns in `translation.columns`.
2. Select the card of a source. Each card shows the first questions, the number of samples and the splits. A window opens with the number, ID, text and labels of all pairs in the source, ten on each page. Use the view toggle in the header to switch between **Reader** (vertical layout) and **Table** (columnar layout with horizontal scroll). The page and loaded data stay the same when you switch views. Close it with **Esc** or a click outside it.
3. Filter by split, crop or question type. An empty filter includes all values.
4. Choose the random, stratified or all method. Stratified sampling rotates between split and crop combinations.
5. Set the sample size and seed. The same seed gives the same sample. Select **Shuffle** to preview a sample with a new seed. The all method has no sample size.
6. Select **Preview sample** and check the actual count before **Confirm selection**. The preview shows up to ten rows.

The **Statistics** pane follows the filters. It shows the splits, crops, diseases and question types of the matching samples. The API never selects `held` rows, so the pane excludes them.

The API keeps the matching pairs of each group together. The last group can exceed the sample size.
A sample size above the eligible count selects all eligible pairs.

The console names a source after its file, without the `.parquet` extension. Select **Rename** on a dataset card to change its name. Select **Delete** to remove the dataset and its saved selections. The API refuses the delete when a run or calibration run references the dataset.
The API stores the snapshot, name, criteria, column mapping and ordered pair IDs under `<app.data_dir>/datasets/`.

### Choose the models on the console

First, list the models in the YAML file. The shipped `configs/default.yaml` lists two.

1. Add each model under `model_options`. The key is the name that the console shows.
2. To see the estimated cost of a run, add the price of each model under `prices`, in USD for one million tokens.
3. Restart the API.

```yaml
model_options:
  my-model: {model: "openai:your-model", settings: {thinking: low}}
prices:
  "openai:your-model": {input_price: 1.0, output_price: 2.0}
```

Then choose the models:

1. Open **Settings**.
2. Select a model for each role. **YAML file** keeps the model that the YAML file sets for the role.
3. Select **Save settings**.

New runs use the new models without a restart, and the choices stay after a restart. The API refuses a save in these cases:

- A run is active.
- `OPENAI_API_KEY` is not set.
- A judge has the same model as the translation, and `validation.allow_same_model_as_translation` is `false`.

A save does not ask the provider for the model. Look at the top of the **Dashboard** to see if your key can use it.
A run that you resume must have the same models as at its start.

To return to the models of the YAML file while the API is stopped, delete `<app.data_dir>/settings/model-choices.json`. Do this if a change of the YAML file makes a saved choice invalid, because the API then does not start.

If console production is active, saving model choices turns production off immediately. If the API started directly from a `locked.yaml`, choosing models that differ from the lock turns production off until you choose the locked models again.

### Manage prompts and production

Use the **Prompts** screen to version translation and validation prompts, compare revisions, inspect separated metrics, and activate a verified production policy without a restart.

1. Open [Prompts](http://127.0.0.1:5173/#/prompts) and choose the **Translation** or **Validation** tab. Existing prompts from the YAML file, past runs, and calibration runs appear as numbered versions (`v1`, `v2`, ...).
2. To create a revision, enter the prompt text and an optional note, then select **Create** or **Create & activate**.
3. Select **Open** on any version to view its full text, its separated calibration metrics (`refine`, `grid`, and held-out `final`), and the API runs that used it. Validation versions also show per-judge and planted-error metrics.
4. Use **Compare from** and **Compare to** to view a line diff between two versions in the same family.
5. Select **Pick active** to switch the active prompt for that family without restarting. The other family keeps its active prompt.
6. After a calibration run reaches `locked`, select **Activate for production** in the **Calibrated production policies** panel (or on the **Calibration** screen). The runtime swaps immediately to the locked models and prompts. Select **Deactivate** to turn console production off and restore your saved model choices and YAML prompts.

The API refuses a prompt switch or production toggle while an API run is active (`409`).
Each run page on **Dashboard** links to the exact prompt versions that the run used (`Translation vX`, `Validation vY`), and the **Calibration** screen links to the currently active prompts.

| Route under `/api/v1/prompts` | Purpose |
|---|---|
| `GET` on the collection | List discovered translation and validation versions, active versions, production policy status, and locked calibration policies. |
| `GET /{kind}/{version}` | Read full prompt content, separated calibration metrics (`refine`, `grid`, `final`), and API runs (newest first). |
| `GET /{kind}/diff?from_version=&to_version=` | Compute a line diff between two versions of one family. |
| `POST /{kind}` | Create an immutable version (`content`, optional `note`, optional `activate`). Returns `201`, `409` on duplicate content or active runs, `415` on non-JSON browser POST, `422` on blank content. |
| `PUT /active` | Switch `translation_version`, `validation_version`, or both without restarting. Returns `409` while a run is active. |
| `POST /production/activate` | Verify and activate `calibration_run_id`'s `locked.yaml` live. Returns `409` when ineligible or a run is active, `422` when a required API key is missing. |
| `POST /production/deactivate` | Turn off console-activated production and restore saved model choices and YAML prompts. Returns `409` for a startup `locked.yaml` or an active run. |
| `GET /runs/{run_id}` | Return the exact translation and validation prompt versions pinned by an API run. |

#### Move the settings of an earlier version

An earlier version saved the connection, keys, models and prices on this screen. The API no longer reads those files and gives no warning. If `<app.data_dir>/settings/` contains `models.json` or `api-keys.json`, do these steps before you start the API:

1. If you saved another base URL, copy it from `models.json` to `providers.openai.base_url` in the YAML file. Without this step, the API sends the key to OpenAI.
2. Copy the models that you need to `models` or `model_options`, and their prices to `prices`.
3. Copy the key from `api-keys.json` to `OPENAI_API_KEY` in `.env`.
4. Delete `models.json` and `api-keys.json`.

### Run translation and validation

1. Configure the translation model and the judge models in [Settings](#choose-the-models-on-the-console) or in the YAML file. Configure the glossary in the YAML file. Restart the API after a change to the file.
2. Choose **Trial run** to try translation and validation before calibration. Use **New batch** for production after activation.
3. Import and confirm a sample in **Sources**, or confirm one on the page of the run mode.
4. Enter a **Run ID** to name the run, or leave the field empty for an automatic ID. The automatic ID is `run_` followed by an RFC 9562 UUIDv7, for example `run_01a2ca90-e9df-7138-bda5-02bbec074c2a`. A custom ID uses at most 128 letters, numbers, hyphens and underscores. The API refuses an ID that exists.
5. Choose a **Delivery**. **Direct** sends each model request as it comes. **Batch** sends the requests of a chunk together in one provider batch per model and waits for the provider, at the batch price. The **Batch** option is disabled when a model of the run has no batch API. When you select **Batch**, **Processing size** defaults to the whole selection, because one provider batch serves one chunk. You can still edit it.
6. Set **Processing size** to the number of pairs per chunk. Enable **Auto repair** if needed.
7. Read the **Estimated cost**. It uses the average cost for each pair of the newest run with the same delivery, so live-priced and batch-priced runs never mix.
8. Start the run. The run page shows the progress, links to the exact translation and validation prompt versions used, the tokens and estimated cost of each model, the verdict of each pair and the vote of each judge. For a batch run, the page shows the pending provider batches and their phase while the run waits for the provider, and labels the cost as batch-priced.
9. Open **Dashboard** to compare batches, validated samples, verdicts and estimated costs across sources. A batch run shows a **Batch** label in the run history and in the header of its run page.

The top of the dashboard shows the status of the API and of each configured model:

| Status | Meaning |
|---|---|
| `AVAILABLE` | The API key can use the model. |
| `NOT FOUND` | The provider does not have the model, or the API key has no access to it. |
| `UNKNOWN` | The provider did not confirm the model, for example after a timeout. |
| `NO CREDIT` | The provider refused a call in the newest run of the model, because the account has no credit. |
| `LIMIT REACHED` | The provider refused a call in the newest run of the model, because of a spend or usage limit. |

`NO CREDIT` and `LIMIT REACHED` stay until a later call to the model succeeds.
The console cannot show the credit that is left, because OpenAI has no public API for it. Select **OpenAI billing** to see it.

The run history shows the name, type, start time, status, source and result of each run. The newest run is first.
An automatic ID shows as a number. Point to the title of the run page to see the full ID. **Run 1** is the oldest run. Named runs also take a number in this count, but show their name.
Pair numbers on the run page follow the order of the verdicts. Point to a pair number to see its full ID.

**Cancel** waits for the current chunk. For a batch run, **Cancel** also cancels the provider batches that still wait, and keeps the completed results. On a failed batch run, **Cancel batches** cancels the provider batches that are still pending. Use **Resume** after a cancellation or failure. A resume of a batch run collects the saved provider batches instead of sending new requests. If the API process crashes during a run, the run shows as failed.
A resume checks the original selection and source. The API refuses a resume after the active policy changes. Keep one API worker and the same data directory.
Trial runs and production store separate results under `<app.data_dir>/api-runs/`.
An API shutdown stops the local polling of a batch run but leaves its provider batches running at the provider. After a restart, **Resume** collects them. If the process dies during the creation of a provider batch, a resume can send a new batch for the same requests. `openai_store: false` does not apply to the files of the Batch API; after a crash, delete leftover files in the provider dashboard.

| Route under `/api/v1` | Purpose |
|---|---|
| `GET /pipeline/config` | Check the API version, active policy and available workflows, including `capabilities.batch_delivery`. |
| `GET /pipeline/models` | Ask the provider if each configured model is available. The check uses no tokens. |
| `GET /settings/models` | Read the names in `model_options`, and the choice and YAML model of each role. |
| `PUT /settings/models` | Replace all choices with `{"choices": {"translation": "gpt-6-luna"}}`. A role that is `null` or absent uses its YAML model. Returns `409` while a run is active and `422` for an invalid choice. |
| `POST /datasets/import?name=` | Upload Parquet bytes as `application/octet-stream`. The optional `name` has 1 to 120 characters. A new import of the same content with a `name` renames the source. |
| `GET /datasets` | List the sources with their names and sample counts. |
| `PATCH /datasets/{dataset_id}` | Send `{"name": "..."}` to rename a dataset. Returns the updated summary; `404` for an unknown ID, `409` when the snapshot changed on disk. |
| `DELETE /datasets/{dataset_id}` | Delete a dataset and its saved selections. Returns the deleted IDs; `404` for an unknown ID, `409` when a run or calibration run references the dataset. |
| `GET /datasets/{dataset_id}/pairs?offset=&limit=` | Read one page of the pairs in a source, in the order of their IDs. The maximum `limit` is 100. |
| `POST /selections/preview`, `POST /selections` | Preview or confirm the same selection request. |
| `POST /runs`, `GET /runs` | Start a run from a confirmed selection or list runs. The start request takes `delivery: "live"` (default) or `"batch"`. |
| `GET /runs/{run_id}`, `GET /runs/{run_id}/pairs` | Read progress or verdicts. |
| `POST /runs/{run_id}/cancel`, `POST /runs/{run_id}/resume` | Send `{}` as JSON to stop or resume. The cancel also works on a failed batch run that still has pending provider batches. |
| `POST /runs/{run_id}/gate` | Send `{}` as JSON to run the [batch gate](../architecture/batch-gate.md) and save its report. Returns the report; `404` for an unknown run, `409` while the run is active, `503` when the review database fails. |
| `GET /runs/{run_id}/gates` | List the saved gate reports of a run, newest first. |

A run or gate POST from a browser origin without `application/json` returns 415.

[Calibration](../architecture/calibration.md#commands) lists the calibration routes.

### Review translations

Use one PostgreSQL database per API data directory. Keep the database and run folders together when you move or back up a project.
Set `REVIEW_DATABASE_URL` in `backend/.env` to a PostgreSQL connection string. The database user needs permission to create tables and indexes.
For example, create a local database with `createdb pipeline_reviews` and set `REVIEW_DATABASE_URL=postgresql:///pipeline_reviews`.

Restart the API. It loads missing review items from previous trial and production runs.
Without this setting, runs keep their automated verdicts and review requests return HTTP 503.
Set `validation.images_root` to the directory of source images to display them and check their headers.

If PostgreSQL goes offline, the API can still answer health checks. Review requests can return HTTP 503.
After PostgreSQL recovers, select **Retry**. The API reconnects and restores missing items from saved checkpoints.
If a run failed during a queue write, select **Resume** to finish it.

The review screen has two panes. The **Translation review** pane shows the pair, rule flags, judge votes, the repair comparison when attempt 2 exists, and the decision buttons. The **Evidence** pane shows the image with a click-to-enlarge lightbox, glossary terms, labels, and collapsible IDs.

1. Select **Review queue** on a run to see its pending pairs. Select **Queue** in the sidebar to clear filters and see all runs.
2. Filter by run, type or priority. Select a pair or press **N**.
3. Compare the image and both languages. Check flags, votes, glossary terms and any previous translation.
4. Enter your reviewer ID. The browser remembers this ID. The API has no login.
5. Choose **Accept** (**A**), **Edit** (**E**) or **Reject** (**R**). A rejection needs a note.
6. For an edit, change the Vietnamese question or answer. Select **Save edit** or cancel with **Esc**.
7. Correct any blocking errors. The console opens the next matching item after a successful decision.

**Previous** (**P**) and **Next** (**N**) move between items and stop at the page boundaries.

The first decision is final. A review makes no model calls.
After each decision, the sidebar shows the remaining count across all runs.
Open the run on **Dashboard** to filter pairs by verdict. The **Accepted** count includes edited pairs.
By default, blocking rules have priority P0, failed repairs P1 and judge issues P2.
Change `review_priorities` in the pipeline YAML to adjust the order. The oldest item comes first within a priority.

| Route under `/api/v1/validation/reviews` | Purpose |
|---|---|
| `GET` on the collection | Filter by `run_id`, `kind`, `priority` and `status`. Use `limit` and `offset` for pages. |
| `GET /{review_id}` | Read evidence, the original translation and any saved decision. |
| `GET /{review_id}/image` | Read the local JPEG, PNG or WebP image. |
| `PATCH /{review_id}` | Send `action`, `reviewer` and an optional `note`. Use `accept`, `edit` or `reject`. |

An edit requires both `question_vietnamese` and `answer_vietnamese`. A rejection requires `note`.
The default status is `pending`. Use `resolved`, `accepted` or `rejected` for past decisions.
A stale decision returns 409. An invalid edit returns 422 and leaves the review open.

### Run the batch gate

1. Open **Batches** and select a run that is not running (typically a completed run).
2. Click **Run batch gate**. The API runs the [batch gate](../architecture/batch-gate.md) and saves the report. The first successful run also draws the blind audit sample.
3. Read each check as PASS, FAIL or NOT RUN. The report gives the reason when a check has no result.
4. The result is READY FOR AUDIT, PASSED or BLOCKED. **Gate history** keeps each report.

### Grade the blind audit

The blind audit needs `REVIEW_DATABASE_URL`, as in [Review translations](#review-translations), and the `audit` section of the pipeline YAML. Graders need the images in `validation.images_root`.

1. Run the batch gate until the result is READY FOR AUDIT. Click **Open blind audit**.
2. Type your name. Use the same name as on the Review screen, because the audit does not give you a pair that you reviewed.
3. Compare the image, the English text and the Vietnamese text. Choose **Error** (key `1`) or **No error** (key `2`), and add a note if necessary.
4. Click **Save grade**. You cannot change a saved grade.
5. If the image does not load, click **Try again**. If the image is not on your machine, skip the pair. Another grader must grade it, or you can grade it on a machine that has the image.
6. Some pairs need a second grader. When no pair is left, the screen shows if other people must still grade.
7. After the last grade, run the batch gate again to get PASSED or BLOCKED.

[Batch gate](../architecture/batch-gate.md#settings) explains the ceilings, the sample sizes and the limit of samples.

| Route under `/api/v1/audits` | Purpose |
|---|---|
| `GET` on the collection | List the samples that still need grades, with their progress. |
| `GET /{run_id}/next?grader=&skip=` | Get the next pair for this grader. `skip` is an optional item ID and can repeat. Returns `404` for a run without a sample and `409` when the batch used all its samples. |
| `GET /items/{item_id}/image` | Read the local JPEG, PNG or WebP image. |
| `POST /items/{item_id}/grade` | Send `grader`, `has_error` and an optional `note`. The same grade again succeeds. Another grade, a pair that the grader reviewed or already graded, and a used sample limit return `409`. |

### Calibrate from the console

Choose **Open Calibration** on a confirmed sample. Opening Calibration directly uses the configured source for a new run.

1. Open [Calibration](http://127.0.0.1:5173/#/calibration). Enter a new or existing run ID and select **Open run**. A calibration run ID has at most 64 characters.
2. Select **Run Refine**. Each step can take several minutes.
3. Grade each translation. Select **Yes** if it contains an error, or **No** if it does not. The tab keeps your draft until you submit the sheet.
4. Select **Save grades**, then run the same step again. This completes the step using the saved model responses.
5. Repeat for **Grid** and **Final**. Open **Calibration report** to inspect the results.

If the prompts need changes before Grid starts, create and activate a new version on the [Prompts screen](#manage-prompts-and-production) without restarting the API, then run the next Refine round.
After an interruption, reopen the same run ID. Use the console for runs with an imported sample.
A successful Final writes `locked.yaml`. Select **Activate for production** on the Calibration or Prompts screen to enable production live without a restart, or start the API with `PIPELINE_CONFIG_PATH` set to that file.

### Test the console offline

Run these commands from `backend/`. Chromium uses isolated test servers on temporary ports.
The test serves the frontend and FastAPI, uses temporary data and replaces model calls with local test doubles.
Set `CHROMIUM_EXECUTABLE` to use an existing browser and skip the install command.

```bash
uv run --with playwright playwright install chromium
uv run --with playwright python -m pytest -q tests/integration_tests/test_console_e2e.py
# Use a separate PostgreSQL database. Each test creates and drops its own schema.
TEST_REVIEW_DATABASE_URL=postgresql:///pipeline_reviews_test uv run --with playwright python -m pytest -q tests/integration_tests/test_reviews.py
# The full suite. The variable serves every PostgreSQL test, not only test_reviews.py.
TEST_REVIEW_DATABASE_URL=postgresql:///pipeline_reviews_test uv run --with playwright python -m pytest -q
```

### Screens without an API

These screens hold their state only in the browser: Glossary, Activity, Relabel, Groups, Image pair and Quarantine. A reload loses their changes.

## Hooks

- **pre-commit:** whitespace and YAML hygiene, private-key detection, Ruff fix and format.
- **commit-msg:** Conventional Commits.
- **pre-push:** the test suite.

## Data and notebooks

`backend/data/` stays local and is ignored by git; see [Data layers and storage](../architecture/ingestion.md#data-layers-and-storage) for its planned Medallion layout. Notebooks import from `src` and hold no pipeline logic, so every result they show can be rerun from the app.

## Docker

The image holds the locked dependencies, `src/`, and `configs/`, and starts the app on port 8000 with the same `uv run uvicorn` command used locally. Mount your local `data/` directory to share files with the container (a Docker Compose setup adding local PostgreSQL is planned):

```bash
docker build -t data-pipeline .
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env -v "$PWD/data:/app/data" data-pipeline
```

Bind to `127.0.0.1`, because the API has no login.
