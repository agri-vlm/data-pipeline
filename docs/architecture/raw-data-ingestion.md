# Raw data ingestion

Raw data ingestion accepts local files before the operator chooses a schema. Bronze preserves each original file. Silver maps and joins tables, and separates usable rows from quarantine. Only an explicit publication creates a curated dataset for translation.

| Item | Value |
|---|---|
| Steps | Source registration, Bronze ingestion, profiling, Silver transformation, curation |
| Input | Local files: CSV, Parquet, JSON, JSONL, JPEG, PNG, WebP and image ZIP |
| Output | Bronze snapshots, Silver results with quarantine, curated datasets |
| Next stage | [Translation](translation.md) |
| Code | `backend/src/ingestion/`: `store.py`, `archive.py`, `bronze_store.py`, `source_service.py`, `profiler.py`, `silver.py`, `silver_store.py`, `silver_service.py` |
| Status | Implemented as a local API with the [review console](../development/local-development.md#frontend). |

## How it works

### Bronze and catalog

The local API accepts CSV, Parquet, JSON, JSONL, JPEG, PNG, WebP and image ZIP files.
A source requires a name, revision and files. The licence can remain unknown during ingestion.
A source type, training restriction and image source can describe intended use. These settings do not impose a table schema.
Reject unsafe paths, invalid archives, empty uploads and ambiguous file names.
ZIP members with unsafe paths, symlinks or encryption are refused.
Keep original bytes, names, SHA-256 hashes, sizes, provenance and ingestion time.
The manifest commits the revision. Retries reuse the completed snapshot and run ID.
Changed inputs need a new revision. A lock prevents concurrent publication.
After a worker exit, the next read checks for the manifest before offering a retry.
The catalog and subsequent processing use published files independently of staging.

Profile each table separately. Report row counts, types, nulls, distinct counts, sample rows, mapping suggestions and warnings.
A file that cannot be parsed retains its original bytes and a separate profile error.
The mapping can change without changing Bronze.

### Silver and curation

Open a published QA revision in **Explore**. Select a QA table and optionally a metadata source, revision and table.
The current revision is the default metadata source. Select a different table when both inputs share a revision.
Different revisions can contain files with the same name. Read each table from its own verified Bronze manifest.
Map the two tables separately. Choose one join column per table. Default to the mapped image IDs when available.
Match trimmed text by exact equality. Preserve leading zeros. Blank keys never match.
Join keys do not overwrite canonical image IDs. Several QA rows can share one metadata row.
Multiple matches must never multiply QA rows.

The quarantine reasons are:

- `missing question_text`
- `missing answer`
- `missing metadata match`
- `ambiguous metadata match`
- `conflicting <field>`
- `unsupported answer_type`
- `duplicate qa_id`

A blank `answer_type` is valid.

Keep the source row and reason for each rejection. Row numbers start at one and exclude the header. A bad row does not block other rows.
Store results under the QA revision. Record both revisions, tables, mappings and join columns.
**Remap** restores those inputs. Selecting another metadata revision creates a new run and leaves earlier results intact.
An optional image check verifies stored content hashes and supported headers. A failure leaves Bronze intact.

The explorer shows up to five examples from each output. Each Parquet file contains the complete set of rows.

Publication needs `rights_confirmed: true`, a known licence and complete required fields.
Use supplied split groups and splits. Never invent labels, groups or splits to satisfy validation.
Confirmation covers both inputs. If either source is training-only, every published row must use the train split. The existing curated importer checks the complete candidate before publication.
Publishing excludes quarantine rows. The existing direct curated import stays available.
The [split and release requirements](ingestion.md#splits) still apply.

### Workflow and API

All routes use the prefix `/api/v1/ingestion`. Source operations below use `/sources/{name}/{revision}` as their base.

| Request | Result |
|---|---|
| `POST /uploads?filename=...` | Stage one binary file. |
| `POST /sources/profile` | Inspect staged files independently. |
| `PUT /sources/{name}/{revision}` | Register the file list and optional provenance. On a published revision, updates only `license`, `provenance` and `notes` when all structural fields match; returns `409` otherwise. |
| `DELETE /sources/{name}/{revision}` | Delete the source, its Bronze snapshot, Silver results and unshared staging files. Returns `409` when a published dataset, cross-source Silver join, image reference or legacy manifest blocks the delete. |
| `POST /runs` and `GET /runs/{run_id}` | Ingest, retry or inspect a run. |
| `GET /sources` and `GET /sources/{name}/{revision}` | List or inspect registered revisions. |
| `GET …/manifest` | Read the Bronze manifest. |
| `GET …/profile` | Inspect files in Bronze after ingestion. |
| `POST …/verification` | Verify image files independently. |
| `POST …/silver` and `GET …/silver` | Transform selected tables or list saved results and quarantine summaries. |
| `POST …/curate` | Publish an eligible Silver result through the curated importer. |

For `POST …/silver`, the URL identifies the QA revision. The optional `metadata_source` is an exact `name/revision` string.
It requires `metadata_table`. Omit it for a local table.
Pass `qa_key` and `metadata_key` together as original column names or omit both to use the two `image_id` mappings.
Reject keys without a metadata table, incomplete key pairs, unknown columns and unpublished inputs.
The catalog lists ingested revisions for selection. Read their tables through the existing profile endpoint.
Existing QA-only requests, same-revision joins and saved results remain readable.

### Source deletion

`DELETE /sources/{name}/{revision}` removes a raw source revision. The delete runs under the exclusive revision lock and the exclusive Bronze lock.
The API refuses the delete with `409` when any of these references exist:

1. A Silver result of this source whose curated dataset still exists on disk.
2. A Silver result of another source that joins this source as its metadata source.
3. Another registered source whose `image_source` equals this source key.
4. A Bronze manifest without `provenance` (a legacy YAML snapshot, not a console raw source).

An unreadable Silver result also blocks the delete, because it can hide a join.

The deletion order keeps the source recoverable after an interrupted delete. The registry entry moves to `INGESTING` first.
The Bronze manifest is removed before the revision directory. The delete then removes each image that no other snapshot references, the Silver results and the unshared uploads.
The registry JSON and lock file are removed last. Deleting the curated dataset of a Silver result clears its stale `dataset_id` and `license`, which frees the raw source for deletion or re-publication.

## Out of Scope

Composite keys, fuzzy matching, chains of joins, remote connectors, distributed scheduling, automatic same-leaf linking, image scoring and split generation remain separate projects.
These local steps do not certify a research release.

## Further Notes

The offline YAML importer retains its existing format for previously mapped snapshots.
See [local development](../development/local-development.md#ingest-a-source) and [ADR 0001](../adr/0001-data-ingestion-groups-and-split-ledger.md).
