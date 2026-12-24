# Release

The release step checks the release conditions and publishes Gold VI.

| Item | Value |
|---|---|
| Step | `8` (LLD v10 block 5) |
| Input | Batch that passes the [batch gate](batch-gate.md), and the split ledger |
| Output | Gold VI snapshot, SHA-256 manifest, and dataset card |
| Code | No module yet |
| Status | Design |

## Conditions

If a condition fails, the batch becomes a [blocked batch](batch-gate.md#blocked-batch).

| ID | Condition | Pass rule |
|---|---|---|
| — | English source | The batch uses the correct Gold EN release. |
| — | Rights | Each asset has a verified rights basis for its release form. |
| — | Leaf groups | Each known leaf group is in only one split. |
| — | Held images | The release contains no held images. |
| — | Test split | No frozen test image changes its split. |
| — | Linker | The linker passes its [measurement](ingestion.md#linker-measurement). |
| `7.8` | Blind image audit | Upper bound of same-leaf leakage between splits ≤ leakage ceiling |

## Output

The release step writes a Gold VI snapshot, a SHA-256 manifest, and a dataset card. The dataset card comes from the manifest and shows:

1. Overlap of each source with the split ledger
2. Rights basis of each release form
3. Foundation-model exposure, or `unknown` if nobody can verify it
4. Number of groups and QA pairs by source, capture setting, crop–disease, and question type

## Output record

Gold EN and Gold VI use one row type, `GoldQARecord`. Its fields are `pair_id`, `image_id`, `group_id`, `split`, `question_type`, `lang`, `question`, `answer`, and `labels`.

## Open decisions

1. Is the leakage ceiling for the measured rate or for its upper bound? In Phase 1, the measured rate is below the ceiling, but its upper bound is above it.
2. Which record is the blind image audit from Phase 1? Phase 1 has only an automated leakage check.
