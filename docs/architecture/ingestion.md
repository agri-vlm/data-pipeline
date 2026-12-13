# Ingestion: image records, linking and splits

This page specifies how images enter the pipeline, how they are grouped, and how groups get a split: step 2 of the [pipeline overview](pipeline-overview.md). [ADR 0001](../adr/0001-data-ingestion-groups-and-split-ledger.md) records why it works this way; change this page when the details change, and the ADR only when the decision does.

## Image record

Every source adapter maps its records to one shared image record:

| Field | Meaning |
|---|---|
| `image_id` | Assigned by the pipeline from source and source reference |
| `source`, `source_ref` | Source name and the image's id in that source |
| `content_hash` | Hash of the image bytes |
| `license` | Licence of the image, see [Adapters](#adapters) |
| `labels` | Canonical crop and disease labels, through the versioned glossary |
| `group_key` | Best grouping key the source offers, such as a leaf id; `None` if it has none |
| `group_method` | How `group_key` was derived: `metadata`, `filename`, `content` or `none` |
| `parent_id` | Original image of an augmented copy, else `None` |
| `group_id` | Group assigned by linking |
| `capture_setting` | `lab`, `field` or `unknown`; decides which images can form the field test slice and is reported in the dataset card |
| `acquisition` | How the photo was collected, such as web or field survey; optional |

## Adapters

- Only an adapter knows a source's quirks, such as a `leaf_id` column or files numbered by capture order. Code after the adapter reads `group_key` and `group_method` only.
- Each source's config entry states its licence and the basis for using it. The adapter copies that into `license` and overrides it only for a source that licenses images one by one.
- Per-source notes are kept outside the repository.
- Labels are fixed at ingest, before QA generation. `unknown` labels are ignored when checking whether an image's labels conflict; a conflict goes to review.

## Linking

Identical bytes share one stored image by content hash. Then, for every image:

1. **Retrieve candidates:** the union of the top `sscd_k` SSCD neighbours and the top `dino_k` DINOv2-B neighbours.
2. **Verify each candidate pair:** XFeat counts matching keypoints on the leaf area only.
3. **Decide:**
   - at least `auto_merge_inliers` matches: same leaf, merged automatically;
   - from `review_min_inliers` up to that: undecided, sent to review only when the two images sit in different splits;
   - fewer than `review_min_inliers`: different leaves, dropped.
4. **Join** accepted pairs into groups by union-find.

The keys live in `configs/default.yaml` under `link`, together with the pinned embedding model revisions. Proposed starting values are `sscd_k: 5`, `dino_k: 20`, `review_min_inliers: 40` and `auto_merge_inliers: 160`; none is in the file yet, and none is validated. They are retuned from what the blind audit finds merged wrongly or missed.

## Linker measurement

Before release, the linker reports, each as numerator over denominator:

- retrieval recall;
- wrong merges at or above `auto_merge_inliers`;
- misses below `review_min_inliers` or outside the top k.

The test set covers augmented copies and re-photographs of one leaf, with other leaves of the same crop and disease as controls. Pass thresholds are fixed before the measurement runs on the held-out set.

## Splits

- Splits are train, val and test in a 7:2:1 ratio, assigned by group: a whole group goes to one split.
- On the **initial build**, all images are linked first, 7:2:1 splits are assigned per group, and the initial split ledger is written.
- On **incremental updates**, new images are linked against existing groups and inherit their group's split; any link bridging two different splits is held in `4.2` quarantine.
- The split ledger stores one row per `image_id`: its split and whether it is frozen. It persists across runs and is never rebuilt from scratch.
- An augmented image takes its parent's group and split.
- Test images are frozen once released.
- Every QA pair takes its image's split.

## Held images and review

An image is held, in no split, when:

- it links groups that already sit in different splits; or
- its licence is unclear.

Review works from a queue of items, each with a kind (`link_pair`, `quarantine`, `label_conflict`, `leakage_audit` or `qa_validation`), the ids it concerns and a reference to its evidence. For a held image that links two splits, the reviewer either separates the images, which releases the held image into a split, or records the group as spanning two splits and decides where the held image goes. Released test images never move; whether a train image may move to test between releases remains open in [ADR 0001](../adr/0001-data-ingestion-groups-and-split-ledger.md#open-questions).

## Leakage

"No leakage" has two parts:

- zero known groups span two splits; release is blocked otherwise;
- leakage the linker missed is estimated from a random blind audit and reported with a 95% interval.

## Data layers and storage

Status: proposed. The reasons for these technologies are not recorded yet.

| Layer | Content | When written |
|---|---|---|
| raw | Source data and images by content hash; never modified | Ingest |
| staged | Per `run_id`: image pairs, groups, splits, QA | Each run |
| curated | Released images, QA and splits, with a release manifest | Only after the release gate |

Layers are Parquet files, queried with DuckDB. The split ledger and the review queue live in PostgreSQL (Neon), outside any run. A release manifest pins the source versions, the config (thresholds and model revisions) and the snapshot.

## Open questions

- Data scale, which decides exact brute-force search versus an approximate index.
- Whether licences of candidate sources allow publishing translated pairs.
- A field-photo test slice waits for a source with verified provenance; until then test covers lab photos only. When one arrives, it is linked against every source, reposts included, and only field groups that share nothing with train or val are kept.
- What ceiling on residual leakage, as estimated by the audit, is acceptable for release.
- Whether augmenting test images is forbidden.
- Which algorithm `content_hash` uses (SHA-256?).
- Which record wins when two sources hold identical bytes with different licences or labels.
- Whether the data may go to cloud services, such as R2 storage or a hosted VLM API.
