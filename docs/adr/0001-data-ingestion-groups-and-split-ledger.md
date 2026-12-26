# Data ingestion: one record shape for every source, image groups, and a split ledger

Status: proposed

Leakage between splits comes from repeat photos of the same leaf, which neither a source's published split nor pixel-level hashing catches. So we group images by content across all sources, assign splits to whole groups, and keep every assignment in a ledger keyed by image that outlives runs. [Ingestion](../architecture/ingestion.md) specifies how.

## Evidence

Measured on one lab-photo source (Source B), joined to its upstream release by CRC32 and file size. These figures come from that sample source, measured before the Phase 1 target dataset was finalized.

- 56% of test images share a physical leaf (`leaf_id`) with a train image in the published split. This is a lower bound: 27% of images have no `leaf_id` and are not counted.
- Photos of the same leaf spread over pHash Hamming distance 4 to 34, half of them at 20 to 24. At d ≤ 8 pHash finds 1% of same-leaf pairs; at d ≤ 10 chaining merges more than half of all images into one group.
- Simulated on classes that do have `leaf_id`, grouping by a window of 50 file numbers within class and filename prefix still leaves about 7% of test images sharing a leaf with train.

## Decision

- **Group by content, across sources.** Source metadata finds at best part of the repeat photos (the 7% residual above), and the same leaf can reach us through two sources. Each source is a definition file that maps its columns to one shared record, read by the same code; nothing after ingestion reads source-specific fields, so the split never depends on one source's metadata.
- **Key the split ledger by `image_id`, not `group_id`.** Group ids change when a new source merges groups; an image's split must not.
- **Freeze test images once released, and hold instead of moving.** Moving a released test image into train would invalidate results already reported on that test set. An image that would join groups already in different splits stays out of every split until a person reviews it.
- **Augmented images inherit their parent's group and split.** Recomputing could put an augment of a test image into train.
- **The linker is not validated yet.** SSCD and DINOv2-B retrieval followed by XFeat verification is the current candidate (the Phase 1 single-source build uses an automated threshold while multi-source thresholds remain starting values; `pHash + cosine` near-duplicate rules were dropped). Multi-source thresholds are accepted only once the linker measurement passes criteria fixed before it runs.

## Considered options

- **pHash grouping alone:** rejected, it misses same-leaf photos, per the evidence above.
- **pHash as a linking stage before embeddings:** dropped, for the same evidence: 1% recall at d ≤ 8, one group holding more than half of all images at d ≤ 10.
- **Re-splitting every batch from scratch:** rejected, an image could move from test to train between releases.
- **Assigning new groups by a hash of `group_id`:** rejected, it cannot keep class proportions and breaks when groups merge.

## Consequences

- The ledger is state shared across runs, so it lives outside the [run folders](../architecture/pipeline-overview.md#run-folders).
- A release records the dataset version together with the embedding model version and thresholds it was built with.

## Open questions

- How to resolve a confirmed cross-split group when the test image is frozen: drop the train image from train, or allow moving a train image to test between releases?
