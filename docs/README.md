# Documentation

## Reading map

| Document | Read when |
|---|---|
| [Pipeline overview](architecture/pipeline-overview.md) | Changing any stage, the rules stages share, or the datasets and runs of the API |
| [Requirements](architecture/requirements.md) | Checking what the system provides, what it guarantees and what is still planned |
| [Ingestion](architecture/ingestion.md) | Adding a data source, or changing the image record, new QA pairs, linking, splits or review |
| [Raw data ingestion](architecture/raw-data-ingestion.md) | Preserving originals in Bronze, mapping tables in Silver, reviewing quarantine and publishing curated datasets |
| [Calibration](architecture/calibration.md) | Changing how models, prompts and thresholds are selected and locked |
| [Translation](architecture/translation.md) | Changing how Curated English is loaded, divided into batches or translated |
| [Validation](architecture/validation.md) | Changing the pair rules, the judges, the routes or the human review |
| [Batch gate](architecture/batch-gate.md) | Changing the batch checks, the blind audit or the handling of a blocked batch |
| [Release](architecture/release.md) | Changing the release conditions or the Gold output |
| [ADR 0001: Data ingestion](adr/0001-data-ingestion-groups-and-split-ledger.md) | Questioning why images are grouped by content or why the split ledger is keyed by image |
| [Local development](development/local-development.md) | Setting up, running the app, the review console or calibration, or building the Docker image |
| [Contributing](../CONTRIBUTING.md) | Branching, committing, opening a PR, or logging progress |

## Conventions

- Human documents carry no YAML frontmatter.
- When you add, rename or retitle a document, update the reading map in the same commit.
- Update the document that owns a fact rather than restating it elsewhere; link to it instead.
