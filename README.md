# data-pipeline

Builds an English–Vietnamese visual question answering (VQA) dataset for plant diseases.

Phase 1 builds a curated English VQA release (Bronze → Silver → Gold EN); Phase 2 translates it into Vietnamese, validates every pair, and gates each batch before releasing Gold VI. The repository currently holds the FastAPI scaffold and architecture docs for the local-first pipeline; see the [pipeline overview](docs/architecture/pipeline-overview.md).

## Project layout

| Folder | Purpose |
|---|---|
| `src/` | Pipeline stages and FastAPI app |
| `configs/` | Pipeline configuration |
| `data/` | Local datasets and pipeline outputs |
| `tests/` | Automated tests |
| `notebooks/` | Data exploration |
| `docs/` | Project documentation |
| `.okf/` | Documentation metadata |

## Development

- [Local setup and commands](docs/development/local-development.md)
- [Contribution guide](CONTRIBUTING.md)
