# Local development

## Setup

The Python project lives in `backend/`. Run the commands on this page from that folder unless a section says otherwise; paths in the settings are relative to it.

1. Install [uv](https://docs.astral.sh/uv/). It installs Python 3.12 from `.python-version` when missing.
2. Run `uv sync`, then `uv run pre-commit install` to install the pre-commit, commit-msg and pre-push hooks.
3. Copy `.env.example` to `.env`.

## Settings

`backend/src/app_config.py` is the only place that reads environment settings:

- Secrets and paths come from the environment or `.env`. Nested groups use one underscore after the group name, so `LOG_LEVEL` sets `log.level` and `PIPELINE_CONFIG_PATH` sets `pipeline.config_path`. `.env.example` lists every setting.
- Pipeline choices (models, prompts, thresholds) come from the YAML file at `PIPELINE_CONFIG_PATH` (default `configs/default.yaml`). `src/main.py` loads the YAML at startup and stops with an error naming the role, such as `models.translation`, when a `models` entry is invalid. No provider adapter exists yet, so any configured model stops startup with `unknown provider`.

## Everyday commands

| Command | Does |
|---|---|
| `uv run uvicorn src.main:app --reload` | Serve the app at `http://localhost:8000`; feature endpoints under `/api/v1`, API docs at `/docs` |
| `uv run pre-commit run --all-files` | Hygiene checks, Ruff fix and format on every tracked file |
| `uv run pytest` | Run the tests |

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
