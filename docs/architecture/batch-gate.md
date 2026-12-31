# Batch gate

The batch gate checks a full [gate batch](translation.md#batches) and audits a sample of it. It does not do the pair rules of [validation](validation.md) again. A batch that fails does not go to the release.

| Item | Value |
|---|---|
| Step | `7` (diagram 4.7–4.10) |
| Input | Latest `status` of the `N` pairs from [validation](validation.md), and Curated English |
| Output | Batch report |
| Next stage | [Release](release.md), or a [blocked batch](#blocked-batch) |
| Code | `backend/src/validation/gate.py` |
| Status | The deterministic checks and the batch report are implemented. The blind audit and the statistical checks are design. See the [module status](pipeline-overview.md#module-layout). |

## Steps

1. Do check `7.1`. If it fails, go to step 5.
2. Do the other deterministic checks on the full batch. If one fails, go to step 5.
3. Select a sample. People grade it in the [blind audit](#blind-audit). Not implemented yet.
4. Do the statistical checks with the grades and the full batch. Not implemented yet.
5. Write the batch report.
6. If a blocking check fails or has no result, [block the batch](#blocked-batch). If not, set the status to `ready_for_audit`. Step 6 starts no release check, and `ready_for_audit` does not mean released.

The implemented gate runs steps 1, 2, 5 and 6. `POST /api/v1/runs/{run_id}/gate` runs it and saves the report. `GET /api/v1/runs/{run_id}/gates` lists the saved reports, newest first. One API run is one gate batch: the `batch_id` is the run's `selection_id`. The gate returns HTTP 503 when the review database fails.

## Deterministic checks

Each check blocks the batch if it fails. A check reports its offending pairs as `numerator` over the checked pairs as `denominator`, so `0/N` passes and `N/N` means every checked pair failed or the input is corrupt. `passed` is `null` when the check did not run: check `7.1` failed first, or no pair survived to check. A human review decision sets the final status in check `7.1` and supplies edited text for `no_incorrect_merges`, while `checked_text_unchanged` checks the raw verdict that validation and review saw.

| ID | Check | Pass rule |
|---|---|---|
| `7.1` | One result for each pair | Each of the `N` original pairs has exactly one final result. A `rejected` pair counts. A `pending` or `repair` pair fails. Check `7.1` catches a `rejected` pair without a matching review decision. |
| `same_english_source` | Same English source | The selection still names the run's dataset and pairs, and every verdict matches its Curated English pair on all fields. The selection and Parquet SHA-256 are verified on read. The Phase 1 blind image audit record is not checked yet, because the Phase 1 curation and release ledger does not exist. See [release](release.md) open decision 2. |
| `checked_text_unchanged` | Checked text not changed | The text of each surviving (`pass` and `accepted`) pair is the text that validation checked: the verdict matches its saved translation, the `policy_version` matches the validation policy, and the validation policy names the same translation policy SHA-256. An `accepted` pair without a matching review decision fails this check. An `accepted` pair also keeps the exact verdict that the reviewer decided on. The gate does not run the pair rules again. |
| `no_incorrect_merges` | No incorrect merges | Sub-rule A: the same normalized Vietnamese question on the same image does not have conflicting normalized Vietnamese answers. Sub-rule B: among closed pairs whose normalized English answer is one of their labels, distinct normalized English label answers do not collapse into one normalized Vietnamese answer. Long closed descriptions are not labels, so they never trigger sub-rule B. The effective text includes a human edit. |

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

Each gate run saves one `BatchGateReport` atomically to `api-runs/<mode>/<run_id>/gate-reports/<gate_run_id>.json`. The `gate_run_id` is `gate_` followed by an RFC 9562 UUIDv7, for example `gate_01a2ca90-e9df-7138-bda5-02bbec074c2a`. Reports from older versions used `gate_` followed by 12 hex characters; the API still reads them. The report fields are `gate_run_id`, `run_id`, `batch_id`, `created_at`, `status`, `counts_by_status`, and `results`. `status` is `ready_for_audit` only when all four checks have `passed is true`; otherwise it is `blocked`. A batch where every pair was `rejected` is `blocked`, because the checks on the surviving pairs have no result.

Each check adds one `GateResult`. Its fields are `gate_id`, `numerator`, `denominator`, `passed`, `reason`, and `findings`. `numerator` counts the offending pairs. `passed` is `null` when the check did not run. Each finding names a `pair_id`, a `group_id`, or neither, and gives a `reason`.

## Blocked batch

The previous release stays in place. A completed run cannot resume, and the first review decision is final. A corrected batch needs a new run.

The design for a corrected batch:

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
4. What is the limit for the PMI difference between Vietnamese and English, and the minimum number of times that a word must occur?
