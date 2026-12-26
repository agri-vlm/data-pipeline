# Batch gate

The batch gate checks a full [gate batch](translation.md#batches) and audits a sample of it. It does not do the pair rules of [validation](validation.md) again. A batch that fails does not go to the release.

| Item | Value |
|---|---|
| Step | `7` (diagram 4.7–4.10) |
| Input | Latest `status` of the `N` pairs from [validation](validation.md), and Curated English |
| Output | Batch report |
| Next stage | [Release](release.md), or a [blocked batch](#blocked-batch) |
| Code | `backend/src/validation/gate.py` |
| Status | Design. See the [module status](pipeline-overview.md#module-layout). |

## Steps

1. Do check `7.1`. If it fails, go to step 5.
2. Do the other deterministic checks on the full batch. If one fails, go to step 5.
3. Select a sample. People grade it in the [blind audit](#blind-audit).
4. Do the statistical checks with the grades and the full batch.
5. Write the batch report.
6. If a blocking check fails or has no result, [block the batch](#blocked-batch). If not, start the [release check](release.md).

## Deterministic checks

Each check blocks the batch if it fails.

| ID | Check | Pass rule |
|---|---|---|
| `7.1` | One result for each pair | Each of the `N` original pairs has exactly one final result. A `rejected` pair counts. A `pending` or `repair` pair fails. |
| — | Same English source | The pair, image, group, and split match Curated English. The SHA-256 and the blind image audit record from Phase 1 match. |
| — | Checked text not changed | The text of each `PASS` and `accepted` pair is the text that validation checked, with the same `policy_version`. |
| — | No incorrect merges | Closed answers match one-to-one. The same Vietnamese question on the same image does not have conflicting answers. |

`7.2` and `7.3` are not in use. Do not give these IDs to a new check. The answer leak rule, which was `7.2`, is a [pair rule](validation.md#rules-step-51).

## Blind audit

The blind audit is work by people, not a statistical check. It gives the grades for the statistical checks.

| Sample | Pairs |
|---|---|
| Group 1 | `PASS` on attempt `1` |
| Group 2 | `PASS` after `REPAIR`, and all `accepted` pairs |

- A grader does not grade a pair that they reviewed before.
- A grader sees only the image and the English and Vietnamese QA.
- Two graders grade a part of the sample.

## Statistical checks

| ID | Family | Measure | Pass rule | Effect |
|---|---|---|---|---|
| — | Error rate | Errors in group 1 | Upper bound of the error rate ≤ ceiling 1. Use a one-sided hypergeometric bound. | Blocks |
| `7.6` | Error rate | Errors in group 2 | Upper bound of the error rate ≤ ceiling 2. Use a one-sided Wilson bound. | Blocks |
| — | Rater agreement | κ of the two graders | — | Reports |
| `7.5` | Language bias | Text-only check: accuracy of a model that does not see the image | Upper bound of (Vietnamese − English accuracy − reference gap) ≤ gap limit. Use a bootstrap by leaf group. | Warns |
| — | Language bias | Pointwise mutual information (PMI) between the words of a question and its closed answer | No word has a much higher PMI in Vietnamese than its English source | Warns |

The text-only check tells if the translation shows the answer. PMI tells which words cause it. Compare Vietnamese with English, because bias in the English source is not a translation error. Do not calculate PMI for open answers or for rare words.

If a person edits a question to remove a bias, the edited pair goes through validation again. [Release](release.md#language-bias) does the two language bias checks again on all batches, where PMI has more data.

Fleiss' kappa is not a check of the batch. [Calibration](calibration.md#prompt-refinement) uses it to refine the prompts.

## Monitoring

These measures do not block a batch:

1. Disagreement between valid votes
2. Translation style
3. Question templates (`7.4`)
4. Accuracy with shuffled images (`7.7`)
5. Share of pairs that stay, by split, disease, and question type

## Batch report

The report records each gate run, also when a check stops the run early. It gives the reasons by `pair_id` and `group_id`.

Each check adds one `GateResult`. Its fields are `gate_id`, `run_id`, `batch_id`, `numerator`, `denominator`, `ci_upper`, `threshold`, `blocking`, `passed`, and `offending_ids`.

## Blocked batch

The previous release stays in place.

1. Correct or reject the pairs with errors. If the fault is in the input, correct it in calibration or in Phase 1.
2. Send the corrected pairs through [validation](validation.md) again.
3. Select the audit sample from the table below.
4. Create a new `gate_run_id`.
5. Do the batch gate again from `7.1`.

| Data | Audit sample for the new run |
|---|---|
| Changed | Grade the changed part separately. Use the planned independent sample, or grade all of the changed part. |
| Not changed, and a sample exists | Keep the sample. |
| Not changed, and no sample exists | Draw the first sample. |

## Open decisions

1. What happens if κ is too low?
2. Who audits the unchanged pairs if the batch changes before the first sample?
3. What is the maximum number of gate runs? Each new sample adds a chance of a false pass.
4. Which `GateResult` fields hold the `gate_run_id`, the reason, and a check that did not run?
5. What is the limit for the PMI difference between Vietnamese and English, and the minimum number of times that a word must occur?
