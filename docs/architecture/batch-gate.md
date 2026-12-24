# Batch gate

The batch gate checks a full batch and audits a sample of it. A batch that fails does not go to the release.

| Item | Value |
|---|---|
| Step | `7` (LLD v10 block 5) |
| Input | Latest `status` of the `N` pairs from [validation](validation.md) |
| Output | Batch report |
| Next stage | [Release](release.md), or a [blocked batch](#blocked-batch) |
| Code | `backend/src/validation/gate.py` |
| Status | Design. See the [module status](pipeline-overview.md#module-layout). |

## Steps

1. Do check `7.1`. If it fails, go to step 4.
2. Do the other deterministic checks on the full batch. If one fails, go to step 4.
3. Do the statistical checks: the blind audit on a sample, and the text-only check.
4. Write the batch report.
5. If a blocking check fails or has no result, [block the batch](#blocked-batch). If not, start the [release check](release.md).

## Checks

| ID | Type | Check | Pass rule | Effect |
|---|---|---|---|---|
| `7.1` | Deterministic | Completeness | Each of the `N` original pairs has exactly one final result. A `rejected` pair counts. A `pending` pair fails. | Blocks |
| — | Deterministic | English source | The pair, image, group, and split match Gold EN. The SHA-256 and the blind image audit record from Phase 1 match. | Blocks |
| — | Deterministic | Rules | `PASS` and `accepted` pairs pass all the `5.1` rules again. `7.2` is the answer leak rule. | Blocks |
| — | Deterministic | Incorrect merges | Closed answers match one-to-one. The same Vietnamese question on the same image does not have conflicting answers. | Blocks |
| — | Statistical | Blind audit, group 1: `PASS` on attempt `1` | Upper bound of the error rate ≤ ceiling 1. Use a one-sided hypergeometric bound. | Blocks |
| `7.6` | Statistical | Blind audit, group 2: `PASS` after `REPAIR`, and all `accepted` pairs | Upper bound of the error rate ≤ ceiling 2. Use a one-sided Wilson bound. | Blocks |
| `7.5` | Statistical | Text-only check: answer leaks from the translation | Upper bound of (Vietnamese − English accuracy − reference gap) ≤ gap limit. Use a bootstrap by leaf group. | Warns |

`7.3` is not in use. Do not give this ID to a new check.

## Blind audit

- A grader does not grade a pair that they reviewed before.
- A grader sees only the image and the English and Vietnamese QA.
- Two graders grade a part of the sample. κ measures their agreement.

## Monitoring

These measures do not block a batch:

1. Disagreement between valid votes
2. Translation style
3. Question templates (`7.4`)
4. Cue words
5. Accuracy with shuffled images (`7.7`)
6. Share of pairs that stay, by split, disease, and question type

## Batch report

The report records each gate run, also when a check stops the run early. It gives the reasons by `pair_id` and `group_id`.

Each check adds one `GateResult`. Its fields are `gate_id`, `run_id`, `batch_id`, `numerator`, `denominator`, `ci_upper`, `threshold`, `blocking`, `passed`, and `offending_ids`.

## Blocked batch

The previous release stays in place.

1. Correct or reject the pairs with errors. If the fault is in the input, correct it in calibration or in Phase 1.
2. Select the audit sample from the table below.
3. Create a new `gate_run_id`.
4. Do the batch gate again from `7.1`.

| Data | Audit sample for the new run |
|---|---|
| Changed | Grade the changed part separately. Use the planned independent sample, or grade all of the changed part. |
| Not changed, and a sample exists | Keep the sample. |
| Not changed, and no sample exists | Draw the first sample. |

## Open decisions

1. How do pairs from step `1b` pass the English source check? They are not in Gold EN.
2. What happens if κ is too low?
3. Who audits the unchanged pairs if the batch changes before the first sample?
4. What is the maximum number of gate runs? Each new sample adds a chance of a false pass.
5. Which `GateResult` fields hold the `gate_run_id`, the reason, and a check that did not run?
