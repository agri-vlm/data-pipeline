# Documentation

## Reading map

| Document | Read when |
|---|---|
| [Pipeline overview](architecture/pipeline-overview.md) | Changing any stage or the rules stages share |
| [Ingestion](architecture/ingestion.md) | Adding a data source, or changing the image record, linking, splits or review |
| [ADR 0001: Data ingestion](adr/0001-data-ingestion-groups-and-split-ledger.md) | Questioning why images are grouped by content or why the split ledger is keyed by image |
| [Local development](development/local-development.md) | Setting up, running the app, or building the Docker image |
| [Contributing](../CONTRIBUTING.md) | Branching, committing, opening a PR, or logging progress |

## Conventions

- Human documents carry no YAML frontmatter.
- When you add, rename or retitle a document, update the reading map in the same commit.
- Update the document that owns a fact rather than restating it elsewhere; link to it instead.
