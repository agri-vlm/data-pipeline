# data-pipeline

Builds an English–Vietnamese visual question answering (VQA) dataset for plant diseases.

Data generation prepares English question–answer pairs and translates them into Vietnamese. Validation checks the translated pairs and decides whether each batch can be released. The pipeline runs locally as a FastAPI app. See the [pipeline overview](docs/architecture/pipeline-overview.md).

## Project layout

| Folder | Purpose |
|---|---|
| `src/` | Pipeline stages and FastAPI app |
| `configs/` | Pipeline configuration |
| `data/` | Local datasets and pipeline outputs |
| `tests/` | Automated tests |
| `notebooks/` | Data exploration |
| `prototypes/` | Static UI prototypes, not part of the pipeline |
| `docs/` | Project documentation |
| `.okf/` | Documentation metadata |

## Development

- [Local setup and commands](docs/development/local-development.md)
- [Contribution guide](CONTRIBUTING.md)
