# AGENTS.md

## Scope

This repository builds and validates an EN→VI plant-disease VQA dataset. [README.md](README.md) lists the layout; [local development](docs/development/local-development.md) lists the commands.

## Before changing anything

- Read [docs/architecture/pipeline-overview.md](docs/architecture/pipeline-overview.md) before touching a stage.
- Models, prompts and thresholds come from `backend/configs/default.yaml` through `backend/src/app_config.py`. Console model choices live in `settings/model-choices.json` (`backend/src/settings/service.py`); active prompt versions and a console-activated production policy live in `prompts/active.json` and resolve through `backend/src/prompts/resolve.py`. A provider name or threshold literal in a stage is a bug.
- Stages get their model from `app.state.runtimes.current.models`. The lifespan builds that runtime with `backend/src/pipeline/runtime.py`.
- `backend/src/main.py` only configures logging, builds collaborators in the lifespan, and mounts routers under `/api/v1`; workflow code lives in the feature's `service.py`.

## Documentation

- Human docs carry no frontmatter. When you add, rename or retitle a doc, update the reading map in [docs/README.md](docs/README.md) in the same commit.

## Git

Follow [CONTRIBUTING.md](CONTRIBUTING.md): trunk-based, Conventional Commits, PR description from `.github/pull_request_template.md`, and a `PROGRESS.md` entry for landed work. Write issues and PRs in Vietnamese; keep commits and repository files in English.
