# Local development

## Setup

The Python project lives in `backend/`. Run the commands on this page from that folder unless a section says otherwise; paths in the settings are relative to it.

1. Install [uv](https://docs.astral.sh/uv/). It installs Python 3.12 from `.python-version` when missing.
2. Run `uv sync`, then `uv run pre-commit install` to install the pre-commit, commit-msg and pre-push hooks.
3. Copy `.env.example` to `.env`.

## Settings

`backend/src/app_config.py` is the only place that reads environment settings:

- Secrets and paths come from the environment or `.env`. Nested groups use one underscore after the group name, so `LOG_LEVEL` sets `log.level` and `PIPELINE_CONFIG_PATH` sets `pipeline.config_path`. `.env.example` lists every setting.
- Pipeline choices (models, thresholds, the glossary) come from the YAML file at `PIPELINE_CONFIG_PATH` (default `configs/default.yaml`). `src/main.py` loads the YAML at startup and stops with an error naming the location, such as `models.translation`, when a section is unknown or a value is invalid.

### Use an OpenAI model

1. Set `OPENAI_API_KEY` in `.env`. Never commit the key.
2. Add the role under `models` in the pipeline config, as the comment at the top of `configs/default.yaml` shows. `settings` takes the Pydantic AI setting names, such as `thinking` or `service_tier`; a misspelled name stops startup.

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

from src.app_config import app_config, load_pipeline_config
from src.translation.question_table import export_question_table

source_path, release_id, output_directory = sys.argv[1:]
settings = load_pipeline_config(app_config.pipeline.config_path).question_table
if settings is None:
    sys.exit("question_table is missing from the pipeline config")
export_question_table(Path(source_path), release_id, Path(output_directory), settings)
PYTHON
```

- `questions.csv` lists the most frequent questions first. Translators fill in the empty `question_vi` column and save the file as UTF-8 CSV.
- `manifest.json` records the release ID, the SHA-256 of the source file, and the counts.

The export refuses to run when either file is already there, so filled-in translations are never overwritten. Use a new directory for each export.

## Translate sentences

`translate_sentences` in `src/translation/service.py` sends each distinct sentence to the model once, together with the prompt in `src/translation/prompt_template.py` and the glossary named under `translation` in `configs/default.yaml`. It calls a paid API, so try a short list first.

1. [Set up an OpenAI model](#use-an-openai-model) for the `translation` role.
2. Create a glossary and add the `translation` section, as the comment in `configs/default.yaml` shows. The repository has no glossary until the source data is chosen.
3. Replace the placeholder and run the command below. It translates the questions of an exported [question table](#export-the-question-table).

```bash
uv run python - <questions.csv> data/runs/question-translations.jsonl <<'PYTHON'
import asyncio
import csv
import sys
from pathlib import Path

from src.app_config import app_config, load_pipeline_config
from src.inference.model_factory import build_models, build_providers
from src.translation.prompt_template import SourceSentence
from src.translation.service import translate_sentences

table_path, output_path = map(Path, sys.argv[1:])
config = load_pipeline_config(app_config.pipeline.config_path)
role_configs = {"translation": config.models["translation"]}
providers = build_providers(config.providers, role_configs, api_keys={"openai": app_config.openai.api_key})
model = build_models(config.providers, role_configs, providers)["translation"]
with table_path.open(encoding="utf-8-sig", newline="") as file:
    question_column = config.question_table.table_columns.question
    sentences = [SourceSentence(row[question_column]) for row in csv.DictReader(file)]
asyncio.run(translate_sentences(model, sentences, output_path, config.translation))
PYTHON
```

For a short answer, pass a question as context: `SourceSentence("Virus.", example_question="What causes this disease?")`.

Each line of the output is one result: the source text, the example question, the translation, the status, the reason for a failure, the model with its address and settings, and the versions and SHA-256 hashes of the prompt instructions and glossary.

- **Continue a run:** run the same command again. It skips `translated` sentences and tries `failed` ones again.
- **Failures:** an empty, cut-off or filtered response is retried once, then saved as `failed`. Any other error, such as a wrong key or an exhausted quota, stops the run and keeps the saved lines.
- **New versions:** changing the model, `base_url`, any model setting except `service_tier`, the prompt version or the glossary version translates every sentence again. When you edit the prompt, change `PROMPT_VERSION` beside it. When you edit the glossary, save it as a new file and change its path and version in the config. If you forget the version, the next run on the same output file stops before calling the model and names what changed.
- **Write the glossary:** the CSV has the columns `english`, `vietnamese` and `kind`, and every row needs all three. In Excel, save it as "CSV UTF-8 (Comma delimited)". A file separated by semicolons is refused.
- **Reading the file:** lines are only added, so a sentence can have an earlier `failed` line or lines from older versions. Select the `translated` lines of the versions you need.

## Frontend

`frontend/` is the review console in plain HTML, CSS and JavaScript, with no build step. It holds no sample data: the lists stay empty, and buttons that need a missing endpoint are disabled. The only call it makes is `GET /health` on `http://127.0.0.1:8000`, to show whether the API answers; the other endpoints it shows are proposals. The command below serves it at `http://localhost:5173` with Python, so there is nothing to install. From the repository root:

```bash
npm --prefix frontend run dev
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
