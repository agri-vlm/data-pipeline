# Local development

## Setup

The Python project lives in `backend/`. Run the commands on this page from that folder unless a section says otherwise.

1. Install [uv](https://docs.astral.sh/uv/). It installs Python 3.12 from `.python-version` when missing.
2. Run `uv sync`, then `uv run pre-commit install` to install the pre-commit, commit-msg and pre-push hooks.
3. Copy `.env.example` to `.env`.

## Settings

Edit `configs/default.yaml` for both the API and the calibration CLI. Set the API title, log level and output directory under `app`. The same file holds the models, prompts, input paths, column names and thresholds.

- Paths in YAML start from the folder that contains the file. Leave `app.data_dir` commented to keep existing runs under `PIPELINE_DATA_DIR`. The fallback is `data/` in the working directory. Input paths are independent of `app.data_dir`.
- Keep `OPENAI_API_KEY` in the environment or `.env`. Set `PIPELINE_CONFIG_PATH` there to select another YAML file.
- The CLI option `--config PATH` selects a file for one command. It takes precedence over `PIPELINE_CONFIG_PATH`.
- Each omitted `app` field falls back to its environment setting. These settings are `APP_TITLE`, `LOG_LEVEL` and `PIPELINE_DATA_DIR`. A relative `PIPELINE_DATA_DIR` starts from the working directory.

The API reads the file at startup. Restart it after changes. An unknown section or invalid value stops startup with the location of the error.

### Use an OpenAI model

1. Set `OPENAI_API_KEY` in `.env`. Never commit the key.
2. Add the role under `models` in the pipeline config, as the comment at the top of `configs/default.yaml` shows. `settings` takes the Pydantic AI setting names, such as `thinking` or `openai_service_tier`; a misspelled name stops startup.

The app stops at startup when a role uses OpenAI and the key is missing. It does not call OpenAI at startup, so a wrong key or model name fails on the first request. A wrong setting value also fails on the first request. `openai_store: false` under `providers` asks OpenAI not to store responses; keep it when you write another config file. When the provider sets `base_url`, the key is sent to that address.

OpenAI is the only supported provider; any other stops startup.

## Everyday commands

| Command | Does |
|---|---|
| `uv run uvicorn src.main:app --reload` | Serve the app at `http://localhost:8000`; feature endpoints under `/api/v1`, API docs at `/docs` |
| `uv run pre-commit run --all-files` | Hygiene checks, Ruff fix and format on every tracked file |
| `uv run pytest` | Run the tests |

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

1. Set `OPENAI_API_KEY` in `.env`.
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

## Ingest a source

A YAML file declares each [source](../architecture/ingestion.md#sources). Keep it in the git-ignored `data/sources/`. This one, `data/sources/field_photos.yaml`, reads a CSV file of field photos and its image folder:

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

The console calls the local API on port 8000. The API allows requests from `http://127.0.0.1:5173` and `http://localhost:5173`.
Keep both services on the local machine. The API has no login. Dry runs, calibration and production can all incur model charges.

To run calibration from the console, complete steps 1 to 3 of [Run calibration](#run-calibration).
Start the API from `backend/` with the same configuration you would use for the CLI.

```bash
PIPELINE_CONFIG_PATH=configs/pilot.yaml uv run uvicorn src.main:app
```

### Import and select a sample

1. Open [Sources](http://127.0.0.1:5173/#/sources). Import one joined Curated English Parquet file with the columns in `translation.columns`.
2. Filter by split, crop or question type. The API excludes `held` rows. The right pane shows the splits, crops, diseases and question types of the matching samples.
3. Choose random, stratified or all. Stratified sampling rotates between split and crop combinations.
4. Set a target and seed. Select **Preview sample** and check the actual count before **Confirm selection**.

The API keeps the matching pairs of each group together. The last group can exceed the target.
A target above the eligible count selects all eligible pairs. The preview shows up to ten rows.
The API stores the snapshot, criteria, column mapping and ordered pair IDs under `<app.data_dir>/datasets/`.
The console shows the file name of each source. To rename a source, import the same content from a file with the new name.

### Run translation and validation

1. Configure `models.translation`, the roles in `validation.judge_roles`, and the glossary. Restart the API.
2. Choose **Dry run** to try translation and validation before calibration. Use **New batch** for production after activation.
3. Set **Processing size** to the number of pairs per chunk. Enable **Auto repair** if needed.
   Enter a **Run ID** to give the run a name. Use letters, numbers, hyphens and underscores. An empty field gives an automatic ID, and the console shows it as a number.
   An ID that exists is refused. You cannot change the ID after the start.
4. Start the run. The run page shows progress, the verdict of each pair and the vote of each judge.
5. Open **Dashboard** to compare batches, validated samples and verdicts across sources.

**Cancel** waits for the current chunk. Use **Resume** after a cancellation or failure.
A resume checks the original selection and source. Keep one API worker and the same data directory.
Dry runs and production store separate results under `<app.data_dir>/api-runs/`.

| Route under `/api/v1` | Purpose |
|---|---|
| `GET /pipeline/config` | Check the API version, active policy and available workflows. |
| `POST /datasets/import`, `GET /datasets` | Upload Parquet bytes as `application/octet-stream` or list snapshots. |
| `POST /selections/preview`, `POST /selections` | Preview or confirm the same selection request. |
| `POST /runs`, `GET /runs` | Start a run from a confirmed selection or list runs. |
| `GET /runs/{run_id}`, `GET /runs/{run_id}/pairs` | Read progress or verdicts. |
| `POST /runs/{run_id}/cancel`, `POST /runs/{run_id}/resume` | Send `{}` as JSON to stop or resume. |

### Calibrate from the console

Choose **Open Calibration** on a confirmed sample. Opening Calibration directly uses the configured source for a new run.

1. Open [Calibration](http://127.0.0.1:5173/#/calibration). Enter a new or existing run ID and select **Open run**.
2. Select **Run Refine**. Each step can take several minutes.
3. Grade each translation. Select **Yes** if it contains an error. The tab keeps your draft until you submit the sheet.
4. Select **Save grades**, then run the same step again. This completes the step using the saved model responses.
5. Repeat for **Grid** and **Final**. Open **Calibration report** to inspect the results.

If the prompts need changes, edit the configuration before Grid starts. Restart the API and reopen the run.
After an interruption, reopen the same run ID. Use the console for runs with an imported sample.
A successful Final writes `locked.yaml`. To activate it, restart the API with `PIPELINE_CONFIG_PATH` set to that file.

### Test the console offline

Run these commands from `backend/` with local ports 5173 and 8000 free.
The test serves the frontend and FastAPI, uses temporary data and replaces model calls with local test doubles.
Set `CHROMIUM_EXECUTABLE` to use an existing browser and skip the install command.

```bash
uv run --with playwright playwright install chromium
uv run --with playwright python -m pytest -q tests/integration_tests/test_console_e2e.py
```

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
docker run --rm -p 8000:8000 --env-file .env -v "$PWD/data:/app/data" data-pipeline
```
