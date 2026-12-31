# data-pipeline

Builds an English–Vietnamese visual question answering (VQA) dataset for plant diseases.

Phase 1 builds the curated English VQA pairs (Bronze → Silver → Curated English); Phase 2 translates them into Vietnamese, validates every pair, gates each batch, and releases the Vietnamese dataset (Gold). The [pipeline overview](docs/architecture/pipeline-overview.md) tracks the implementation of each stage. [Requirements](docs/architecture/requirements.md) lists what the system provides and what is still planned.

## High-level design

[![High-level design: ingestion, preprocessing, calibration, translation and validation, then release of the Vietnamese dataset (Gold)](docs/architecture/hld.excalidraw.svg)](docs/architecture/hld.excalidraw.svg?raw=true)

Click the diagram to open it at full size. To change it, open the SVG file in [Excalidraw](https://excalidraw.com).

The diagram shows the target design. Phase 1 uses [one source](docs/architecture/ingestion.md#phase-1-single-source-automated-build), without multi-source linking or manual review.

## Project layout

| Folder | Purpose |
|---|---|
| `backend/src/` | Pipeline stages and FastAPI app |
| `backend/configs/` | Pipeline configuration |
| `backend/data/` | Local datasets and pipeline outputs |
| `backend/tests/` | Automated tests |
| `backend/notebooks/` | Data exploration |
| `frontend/` | [Review console](docs/development/local-development.md#frontend) for raw source ingestion, Parquet sampling, calibration, translation review and the batch gate |
| `docs/` | Project documentation |

## Development

- [Local setup and commands](docs/development/local-development.md)
- [Contribution guide](CONTRIBUTING.md)
