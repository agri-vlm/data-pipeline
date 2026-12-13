# Documentation

## Reading map

The [bundle index](../.okf/index.md) is the root of the metadata tree covering `docs/` and `CONTRIBUTING.md` (root `README.md` and `AGENTS.md` have no OKF concepts).

| Document | Read when |
|---|---|
| [Pipeline overview](architecture/pipeline-overview.md) | Changing any stage or the rules stages share |
| [Ingestion](architecture/ingestion.md) | Adding a data source, or changing the image record, linking, splits or review |
| [ADR 0001: Data ingestion](adr/0001-data-ingestion-groups-and-split-ledger.md) | Questioning why images are grouped by content or why the split ledger is keyed by image |
| [Local development](development/local-development.md) | Setting up, running the app, or building the Docker image |
| [Contributing](../CONTRIBUTING.md) | Branching, committing, opening a PR, or logging progress |

## Conventions

- Human documents carry no YAML frontmatter. Their [Open Knowledge Format v0.2](https://github.com/GoogleCloudPlatform/open-knowledge-format/blob/main/SPEC.md) metadata lives in `.okf/`, which mirrors the repository paths: `.okf/docs/architecture/pipeline-overview.md` describes `docs/architecture/pipeline-overview.md`.
- A concept's fields are `type`, `title`, `description`, `owner`, `status`, `author`, `stale_after` and `resource`. Its body is one link back to the document. `title` always equals the document's first heading.
- The bundle is edited by hand: a new document gets a concept file copied from a sibling, and a line in the nearest listing `index.md` (`* [Title](path) - description`). A renamed or retitled document updates both in the same commit.
- Update the document that owns a fact rather than restating it elsewhere; link to it instead.
