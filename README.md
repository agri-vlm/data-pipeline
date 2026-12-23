# data-pipeline

Builds an English–Vietnamese visual question answering (VQA) dataset for plant diseases.

Phase 1 builds a curated English VQA release (Bronze → Silver → Gold EN); Phase 2 translates it into Vietnamese, validates every pair, and gates each batch before releasing Gold VI. The repository currently holds the FastAPI scaffold and architecture docs for the local-first pipeline; see the [pipeline overview](docs/architecture/pipeline-overview.md).

## Project layout

| Folder | Purpose |
|---|---|
| `backend/src/` | Pipeline stages and FastAPI app |
| `backend/configs/` | Pipeline configuration |
| `backend/data/` | Local datasets and pipeline outputs |
| `backend/tests/` | Automated tests |
| `backend/notebooks/` | Data exploration |
| `frontend/` | Review console; its lists stay empty until the API has endpoints |
| `docs/` | Project documentation |
| `.okf/` | Documentation metadata |

## Development

- [Local setup and commands](docs/development/local-development.md)
- [Contribution guide](CONTRIBUTING.md)
