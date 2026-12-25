# Release

The release step checks all batches together and publishes Gold, the Vietnamese dataset. Some errors show only when the batches are together. For example, one batch has a leaf in `train`, and a different batch has the same leaf in `test`. The release step does not check the translations again.

| Item | Value |
|---|---|
| Step | `8` (diagram 5.1) |
| Input | All batches that pass the [batch gate](batch-gate.md), and the split ledger |
| Output | Gold snapshot, SHA-256 manifest, and dataset card |
| Code | No module yet |
| Status | Design |

## Conditions

If a condition fails, the batches with the errors become [blocked batches](batch-gate.md#blocked-batch).

| ID | Condition | Pass rule |
|---|---|---|
| — | English source | All batches use the same Curated English version. The [batch gate](batch-gate.md#deterministic-checks) compares the rows. |
| — | Rights | Each asset has a verified rights basis for its release form. |
| — | Leaf groups | Each known leaf group is in only one split. |
| — | Held images | The release contains no held images. |
| — | Test split | No frozen test image changes its split. |
| — | Linker | The linker passes its [measurement](ingestion.md#linker-measurement). |
| `7.8` | Blind image audit | Upper bound of same-leaf leakage between splits ≤ leakage ceiling |

## Language bias

Do the two [language bias checks](batch-gate.md#statistical-checks) on all batches together: the text-only check and PMI. They warn, but they do not block the release.

## Output

The release step writes a Gold snapshot, a SHA-256 manifest, and a dataset card. The dataset card comes from the manifest and shows:

1. Overlap of each source with the split ledger
2. Rights basis of each release form
3. Foundation-model exposure, or `unknown` if nobody can verify it
4. Number of groups and QA pairs by source, capture setting, crop–disease, and question type

## Output record

Curated English and Gold use one row type, `GoldQARecord`. Its fields are `pair_id`, `image_id`, `group_id`, `split`, `question_type`, `lang`, `question`, `answer`, and `labels`.

## Open decisions

1. Is the leakage ceiling for the measured rate or for its upper bound? In Phase 1, the measured rate is below the ceiling, but its upper bound is above it.
2. Which record is the blind image audit from Phase 1? Phase 1 has only an automated leakage check.
