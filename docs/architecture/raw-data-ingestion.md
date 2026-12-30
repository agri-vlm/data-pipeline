# Raw data ingestion

## Problem Statement

A team can receive questions, image metadata and photos at different times.
A blank answer or a new column should never prevent the team from keeping the source.
Metadata can change after a QA revision is complete. Operators need to reuse that revision without uploading it again.

## Solution

**Sources** accepts local files before the operator chooses a schema.
Bronze preserves each original file. The operator can profile each table separately and build Silver from a saved revision.
The operator can join a QA revision to an independently versioned metadata source.
Silver separates usable rows from quarantine. Only an explicit publication can create a curated dataset for translation.

## User Stories

1. As a data engineer, I want to ingest files with different schemas so that I can preserve the original delivery.
2. As a collector, I want to store photos without labels or questions so that I can supply metadata later.
3. As an operator, I want to inspect columns and samples per file so that I can choose the right mappings.
4. As a curator, I want to join questions to metadata and inspect rejected rows so that I can correct errors.
5. As a curator, I want to rerun a mapping against Bronze so that I can reproduce and compare results.
6. As a reviewer, I want to check image files separately so that a skipped check never looks successful.
7. As a translator, I want selection to contain only validated curated datasets so that incomplete rows stay out of translation.
8. As a data engineer, I want to select a metadata revision and join columns so that I can enrich existing QA rows.
9. As a curator, I want to reopen the exact inputs of an earlier run so that I can compare metadata revisions.

## Implementation Decisions

### Bronze and catalog

The local API accepts CSV, Parquet, JSON, JSONL, JPEG, PNG, WebP and image ZIP files.
A source requires a name, revision and files. The licence can remain unknown during ingestion.
A source type, training restriction and image source can describe intended use. These settings do not impose a table schema.
Reject unsafe paths, invalid archives, empty uploads and ambiguous file names.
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
Quarantine missing questions or answers, unsupported `answer_type` values, duplicate QA identifiers and missing or ambiguous metadata matches.
Quarantine conflicts between mapped QA and metadata values.
Keep the source row and reason for each rejection. Row numbers start at one and exclude the header. A bad row does not block other rows.
Store results under the QA revision. Record both revisions, tables, mappings and join columns.
**Remap** restores those inputs. Selecting another metadata revision creates a new run and leaves earlier results intact.
An optional image check verifies stored content hashes and supported headers. A failure leaves Bronze intact.

The explorer shows up to five examples from each output. Each Parquet file contains the complete set of rows.

The operator must confirm usage rights and supply a licence before publishing Curated English.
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
| `PUT /sources/{name}/{revision}` | Register the file list and optional provenance. |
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

## Testing Decisions

Extend the existing FastAPI ingestion and Chromium console tests. Use real files and an isolated data directory.
Exercise the curated importer and sample selector through their existing API contracts. Ingest mixed schemas, unknown columns, incomplete rows and photos without metadata.
Compare original bytes with Bronze. Remove staging in a test workspace and replay with a different mapping.
Check retries, conflicts, unsafe paths, optional image verification, join errors and quarantine counts.
Confirm that incomplete datasets cannot enter selection. Import a complete result and exercise the existing selection checks.

Join one QA revision to two metadata revisions without staging. Check that the output changes and all Bronze bytes stay intact.
Test different column names, matching filenames, missing and duplicate keys, invalid references and restrictions on either input.
Use Chromium to verify source selection, remapping and the saved revision after reload.

## Out of Scope

Composite keys, fuzzy matching, chains of joins, remote connectors, distributed scheduling, automatic same-leaf linking, image scoring and split generation remain separate projects.
These local steps do not certify a research release.

## Further Notes

The offline YAML importer retains its existing format for previously mapped snapshots.
See [local development](../development/local-development.md#ingest-a-source) and [ADR 0001](../adr/0001-data-ingestion-groups-and-split-ledger.md).
