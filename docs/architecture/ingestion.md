# Ingestion: image records, linking and splits

This page specifies how images enter the pipeline, how they are deduplicated and grouped by leaf, how more QA pairs are made, how Phase 1 curates the English pairs, and how splits are assigned and protected. [ADR 0001](../adr/0001-data-ingestion-groups-and-split-ledger.md) records why grouping and the split ledger work this way; update this page when details change, and update the ADR only when the decision itself changes.

## Sources

Use [Add raw source](raw-data-ingestion.md) in the console for original files, including mixed schemas and photos alone.
The console applies mappings in Silver. A parsing error affects only the profile of its table.

The offline YAML importer applies a declared mapping during ingestion. It accepts these source kinds.

| Kind | Input |
|---|---|
| QA only | CSV or Parquet questions and answers, with optional image IDs and no image files |
| Published dataset | QA tables and image files or ZIPs |
| Field photos | A CSV file and an image folder; it may have no QA yet |
| Extra QA | A QA table for images already in Bronze, and no images |

| YAML key | Meaning |
|---|---|
| `name`, `revision` | Identify the snapshot. Letters, digits, `.`, `_` and `-`, starting with a letter or digit |
| `license` | Licence and rights basis of the source |
| `root` | Folder that holds the files |
| `tables` | Comma-separated CSV (UTF-8) or Parquet files, each with a `path` under `root` and an optional `source_split` |
| `images` | Patterns under `root` that match zip files or images |
| `image_source` | `<name>/<revision>` of the snapshot that holds the images |
| `qa_only` | Set to `true` for questions and answers without image files. Otherwise supply exactly one of `images` and `image_source`. |
| `columns` | Record field to column name in the files |
| `required_values` | Record fields that must not be blank |
| `train_only` | The source may only enter `train` |

- Map source columns such as `leaf_id` in the source definition.
- Per-source notes (dataset names and raw counts) stay outside this public repository under `docs/private/`.

## Bronze layout

```
data/bronze/images/<first 2 hash characters>/<sha256>
data/bronze/sources/<name>/<revision>/{images.parquet,manifest.json}
data/bronze/sources/<name>/<revision>/raw/<filename>   # console
data/bronze/sources/<name>/<revision>/records.parquet  # YAML
```

The console stores the exact bytes of each uploaded file. YAML snapshots store mapped values as text.
Both paths use a shared image store and commit the manifest last.
An unreadable ZIP stops ingestion. Changed inputs require a new revision.
A Bronze revision stays immutable until the operator deletes it through the console or API.

The console joins a QA table to one metadata table from the same revision or another published revision.
Select one key column per table. The default uses the two mapped image IDs.
Each Silver run records both source revisions, tables, keys and mappings alongside the accepted and quarantined rows.
A training restriction on either source applies to the joined result.
Publication uses the supplied labels, splits and split groups. The sections below describe the broader curation design.

A QA-only snapshot has an empty image table. Its image IDs remain source values until a later stage links them.
Optional file verification leaves the snapshot unchanged. Curation still enforces grouping and split requirements.

The next stage relies on these rules:

- An image is identified by its snapshot plus `image_id`, which is its file name.
- `train_only` is recorded here and enforced by curation after the split.
- Extra QA takes `crop`, `disease`, `group_key`, `captured_at` and `source_split` from the image's own snapshot.
- Labels must be collected before rows without a question are dropped.

## Image record

Silver maps Bronze rows to one shared image record:

| Field | Meaning |
|---|---|
| `image_id` | File name of the image; unique within its source snapshot |
| `source`, `source_ref` | Source name and the image's ID in that source |
| `content_hash` | Hash of the image bytes |
| `license` | Licence and rights basis of the image; see [Sources](#sources) |
| `labels` | Canonical crop and disease labels, mapped through the versioned glossary |
| `group_key` | Best grouping key the source offers (such as a leaf ID), or `None` |
| `group_method` | How `group_key` was derived: `metadata`, `filename`, `content`, or `none` |
| `parent_id` | Original image of an augmented copy, else `None` |
| `group_id` | Same-leaf group assigned by linking (`split_group_id` in Phase 1 exports) |
| `capture_setting` | `lab`, `field`, or `unknown`; controls eligibility for a field test slice and is reported in the dataset card |
| `acquisition` | How the photo was collected (such as web or field survey); optional |

## Labels

Labels are resolved in Silver, before QA translation. `unknown` labels are ignored when checking for conflicts; unresolved label conflicts go to review and block translation until resolved.

## More QA pairs

This step is optional. It makes QA pairs for new images, and it is part of ingestion because the new pairs are one more source.

1. **Make more QA.** A model makes QA pairs for new images.
2. **Grade the new QA.** A person grades a sample. If the sample fails, correct the prompt and make the pairs again.
3. **Write to Bronze.** The pairs that pass go through the same steps as the pairs from all other sources.

The splits are not known at this point. [Splits](#splits) keeps these pairs in `train` only.

## Linking

Exact duplicates are collapsed before visual linking: identical bytes or identical decoded pixels (MD5 and pixel hash in Phase 1) merge their QA onto one representative image, while duplicates with conflicting labels are quarantined.

Visual linking then groups same-leaf photos in four steps:

1. **Retrieve candidates:** union of the top `sscd_k` SSCD neighbours and the top `dino_k` DINOv2-B neighbours by cosine similarity.
2. **Verify each candidate pair:** XFeat counts matching keypoints on the leaf region only.
3. **Decide** whether two images show the same leaf, using the regime below.
4. **Join** accepted pairs into groups with union-find.

### Phase 1 (single-source automated build)

Phase 1 runs on the primary source without multi-source linking or manual review:

- **Retrieval:** top-5 cosine neighbours from DINOv2 and SSCD (embeddings stored in Silver, sharded and resumable).
- **Verification:** XFeat across 8 orientations; pairs with `≥ 60` matching keypoints merge automatically into one group.
- **Conflicts:** same-leaf images with conflicting labels are quarantined.
- **Leakage gate:** automated same-leaf leakage check must stay `≤ 1%`.
- Near-duplicate `pHash + cosine` rules are not used (if `phash` is stored on the image record, it is metadata only).

### Multi-source linking (proposed starting values)

When combining multiple sources, a three-band policy separates confident merges from borderline pairs:

- `≥ auto_merge_inliers`: same leaf, merged automatically.
- `review_min_inliers` to `auto_merge_inliers - 1`: borderline; sent to human review when the two images sit in different splits (same-split handling is still open).
- `< review_min_inliers`: different leaves, dropped.

Proposed starting values (not yet in `backend/configs/default.yaml` or validated): `sscd_k: 5`, `dino_k: 20`, `review_min_inliers: 40`, `auto_merge_inliers: 160`. These keys will live under `link` alongside pinned model revisions and are retuned from blind-audit false merges and misses—separately from translation/validation calibration.

## Linker measurement

Before release, the linker reports each metric as numerator over denominator:

- retrieval recall,
- false merges at or above the auto-merge threshold,
- misses below the lower threshold or outside top-k.

The held-out evaluation set covers both augmented copies and re-photographs of the same leaf, with other leaves of the same crop and disease as negative controls. Pass thresholds are fixed before running the measurement.

## Phase 1 curation (Bronze → Curated English)

Before Phase 2 translation, Phase 1 curates the primary source down to the target English QA budget (±1%):

1. **Clean and normalize (Bronze → Silver):** verify schema and IDs, drop empty rows, normalize labels through the versioned glossary, and exclude any whole source block that is out of scope (images duplicating an excluded block are kept out of test).
2. **Score every image** on four signals (sanity-checked with 2% planted label errors):
   - **same-leaf group** (linker above),
   - **suspected label error** (cleanlab and KNN agreement),
   - **image quality** (`median ± 3·MAD` within cluster, plus low-resolution flags),
   - **typicality**.
3. **Budget selection:** drop whole images in priority order `T1` sure error → `T2` low quality → `T3` redundant → `T4` too easy until reaching the target QA count (±1%). Retention scales as `n^0.8` with a floor of 200 images per class and a 50% removal cap per class. `T3` and `T4` never touch the test split.
4. **English QA check:** verify automated checks (including same-leaf leakage `≤ 1%`). If a check fails, adjust selection and re-run; otherwise write Curated English: the three splits with a SHA-256 manifest, a drop/merge ledger recording each removed or merged item's step and reason, and a datasheet.

## Splits

- Splits are **70/10/20** (`train` / `val` / `test`), assigned by whole same-leaf group and stratified by crop and disease. Given the same input and config seed, assignment is deterministic.
- **Initial build:** link all images first, assign 70/10/20 splits per group, and write the initial split ledger.
- **Incremental updates:** link new images against existing groups so they inherit their group's split; any image that bridges two different splits is held in quarantine.
- **Split ledger:** stores one row per `image_id` with its `split` (`train`, `val`, `test`), whether it is `frozen`, and whether it is `held` (not yet in any split). It persists across runs and is never rebuilt from scratch.
- **Augmentations and QA:** an augmented image inherits its parent's group and split; every QA pair inherits its image's split.
- **QA pairs from a model:** they stay in `train` only.
- **Frozen test:** released test images never change split.

## Held images and review

An image is `held` (assigned to no split) when:

- it bridges groups that already sit in different splits, or
- its licence or rights basis is unclear.

All manual work goes through one shared review queue. `ReviewItem.kind` selects the view. The code creates only `qa_validation` items. The [blind audit](batch-gate.md#blind-audit) of a batch has its own tables, because its graders must not see the review evidence.

| `kind` | Use |
|---|---|
| `link_pair` | Borderline visual match between splits |
| `quarantine` | Held image that bridges two splits |
| `label_conflict` | Conflicting labels on one image or same-leaf group |
| `qa_validation` | Translated pair with the route `HUMAN` |
| `leakage_audit` | Sample for the blind image audit, a [release condition](release.md#conditions). The grader does not see scores, splits, or IDs. |

The fields of a `ReviewItem` are `review_id`, `run_id`, `kind`, `target_ids`, `priority`, `created_at`, `evidence`, `label`, `note`, `reviewer`, `labeled_at`, `edited_pair`, and `rule_flags`.

**Example of a quarantined bridge:** suppose image `a` is in `train` and released image `b` is in `test`. New image `c` matches both `a` and `b`. Neither `a` nor `b` changes split (`b` is frozen), and `c` stays held. A reviewer inspects the pair:

- If they are **different leaves**, the reviewer splits the link and releases `c` into its split.
- If they are the **same leaf**, the reviewer records the cross-split group and decides where `c` goes. Release remains blocked while any known group spans two splits; how to resolve `a` (drop from train vs move to test) remains open in [ADR 0001](../adr/0001-data-ingestion-groups-and-split-ledger.md#open-questions).

## Leakage

"No leakage" has two parts:

- **Zero known cross-split groups:** release is blocked if any confirmed group spans two splits.
- **Measured residual leakage:** leakage missed by the linker is estimated from a random blind audit and reported with a 95% confidence interval.

## Data layers and storage

Bronze, Silver and Curated import exist. The split ledger and Gold are planned.

| Layer | Content | When written |
|---|---|---|
| **Bronze** | Original source records, QA pairs from a model, and images stored once by content hash; never modified | Ingest |
| **Silver** | Per-`run_id` cleaned tables, embeddings, candidate pairs, groups, and splits | Each run |
| **Run folder** | Translations and validation verdicts of one API run | Each run |
| **Curated English** | Selected English QA pairs with their splits, and a SHA-256 manifest. This is the input of Phase 2, not a release. | After the English QA check |
| **Gold** | Released snapshots of the Vietnamese dataset, SHA-256 manifest, and dataset card | Only after the [release check](release.md) |

Data layers are Parquet files queried with DuckDB. The split ledger and review queue live in PostgreSQL—run locally during development (Docker Compose planned), with Neon as a cloud candidate—outside any single run folder. A release manifest pins source versions, config (thresholds and model revisions), and the snapshot hashes.

## Open questions

- **Scale:** whether data size calls for exact brute-force search or an approximate vector index.
- **Publishing rights:** whether candidate source licences permit publishing translated QA pairs.
- **Field-photo test slice:** Phase 1 test comes from the primary source's non-excluded portion; a dedicated field-photo test slice waits for a source with verified provenance. Once available, it will be linked against every source (reposts included), keeping only field groups disjoint from train and val.
- **Residual leakage ceiling:** acceptable upper bound on audit-estimated leakage for general multi-source releases (Phase 1 uses `≤ 1%`).
- **Same-split mid-band pairs:** what to do with `40–159` XFeat matches when both images already sit in the same split.
- **Test augmentation:** whether augmenting test images is forbidden.
- **Content hash algorithm (resolved):** Bronze `content_hash` is SHA-256; MD5 and pixel hash stay in exact dedup.
- **Byte-identical conflicts:** which record wins when two sources hold identical bytes with different licences or labels.
- **Cloud transfer:** whether dataset images or text may be sent to cloud storage (such as R2) or hosted VLM APIs.
