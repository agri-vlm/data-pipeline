# Batch gate

The batch gate checks a full [gate batch](translation.md#batches) and audits a sample of it. It does not do the pair rules of [validation](validation.md) again. A batch that fails does not go to the release.

| Item | Value |
|---|---|
| Diagram | 4.7–4.10 |
| Input | Latest `status` of the `N` pairs from [validation](validation.md), and Curated English |
| Output | Batch report |
| Next stage | [Release](release.md), or a [blocked batch](#blocked-batch) |
| Code | `backend/src/validation/gate.py`, `backend/src/audits/` |
| Status | The deterministic checks, the blind audit, the error rate checks and the batch report are implemented. The language bias checks are design. See the [module status](pipeline-overview.md#module-layout). |

## Steps

1. Do the check `one_result_per_pair`. If it fails, go to step 5.
2. Do the other deterministic checks on the full batch. If one fails, go to step 5.
3. Select a sample, if the run has none. People grade it in the [blind audit](#blind-audit).
4. If all grades are saved, do the error rate checks.
5. Write the batch report.
6. Set the [status](#batch-report). A `passed` batch can go to the release, but step 6 starts no release check.

The first run of the gate selects the sample and stops at `ready_for_audit`. After the last grade, a person runs the gate again to get the result.

`POST /api/v1/runs/{run_id}/gate` runs it and saves the report. `GET /api/v1/runs/{run_id}/gates` lists the saved reports, newest first. One API run is one gate batch: the `batch_id` is the run's `selection_id`. The gate returns HTTP 503 when the review database fails.

## Deterministic checks

Each check blocks the batch if it fails. A check reports its offending pairs as `numerator` over the checked pairs as `denominator`, so `0/N` passes and `N/N` means every checked pair failed or the input is corrupt. `passed` is `null` when the check did not run: `one_result_per_pair` failed first, or no pair survived to check. A human review decision sets the final status in `one_result_per_pair` and supplies edited text for `no_incorrect_merges`, while `checked_text_unchanged` checks the raw verdict that validation and review saw.

| ID | Check | Pass rule |
|---|---|---|
| `one_result_per_pair` | One result for each pair | Each of the `N` original pairs has exactly one final result. A `rejected` pair counts. A `pending` or `repair` pair fails. This check also catches a `rejected` pair without a matching review decision. |
| `same_english_source` | Same English source | The selection still names the run's dataset and pairs, and every verdict matches its Curated English pair on all fields. The selection and Parquet SHA-256 are verified on read. The Phase 1 blind image audit record is not checked yet, because the Phase 1 curation and release ledger does not exist. See [release](release.md) open decision 2. |
| `checked_text_unchanged` | Checked text not changed | The text of each surviving (`pass` and `accepted`) pair is the text that validation checked: the verdict matches its saved translation, the `policy_version` matches the validation policy, and the validation policy names the same translation policy SHA-256. An `accepted` pair without a matching review decision fails this check. An `accepted` pair also keeps the exact verdict that the reviewer decided on. The gate does not run the pair rules again. |
| `no_incorrect_merges` | No incorrect merges | Sub-rule A: the same normalized Vietnamese question on the same image does not have conflicting normalized Vietnamese answers. Sub-rule B: among closed pairs whose normalized English answer is one of their labels, distinct normalized English label answers do not collapse into one normalized Vietnamese answer. Long closed descriptions are not labels, so they never trigger sub-rule B. The effective text includes a human edit. |

The answer leak rule is a [pair rule](validation.md#rules), not a batch check.

## Blind audit

The blind audit is work by people. It estimates how many wrong translations stay in the batch. It gives the grades for the error rate checks.

| Sample | Pairs |
|---|---|
| Group 1 | `pass` on attempt `1` |
| Group 2 | `pass` on attempt `2`, and all `accepted` pairs |

**An error** is a translation error only: a wrong meaning, number or term, an added or missing idea, leftover English, or Vietnamese that a reader cannot understand. A wrong English source or an image that does not match is not an error here. The grader writes a note, and the batch report shows it.

### Settings

All numbers are in the `audit` section of the pipeline YAML. The code has no default values. Without this section the batch stays at `ready_for_audit`, and the report gives the reason.

| Setting | Starting value | Meaning |
|---|---|---|
| `group_1.ceiling`, `group_1.sample_size` | 0.03, 300 | Highest permitted error rate and number of pairs to grade in group 1 |
| `group_2.ceiling`, `group_2.sample_size` | 0.05, 200 | The same for group 2 |
| `confidence` | 0.95 | One-sided confidence of the upper bound |
| `double_graded_share` | 0.2 | Share of the sampled pairs of each group that two people grade |
| `max_samples` | 2 | Number of samples that one batch can use in one mode. Each new sample adds a chance of a false pass. |

These are starting values. They are not calibrated on real errors yet. With 300 graded pairs, a group 1 of 1,000 to 10,000 pairs passes with at most 4 errors. A group of more than 14,100 pairs passes with at most 3. Between these sizes, the limit is 3 or 4 and depends on the exact size.

The sample keeps a copy of the settings. A later change of the YAML does not change its result.

### Sample

- Each group gives a simple random sample without replacement. A group smaller than its sample size is graded in full.
- The sample holds the effective text, which includes a human edit.
- Only pairs that no person reviewed can get two grades. The rater agreement thus says nothing about `accepted` pairs.
- A sample uses one of the `max_samples` when its first grade is saved. The count covers all runs with the same `batch_id` and mode.
- The sample has a SHA-256 of all surviving pairs, their groups and texts. If these change, the gate blocks the batch and a new run is necessary.

### Grading

- A grader sees only the image, the English and Vietnamese QA, and the progress. The API does not send the group, the status, the judge votes, the pair ID, or the fact that a second person grades the pair.
- A grader does not get a pair that they reviewed in any run. They do not grade the same pair two times.
- The system has no user accounts. It compares the names that people type, and ignores case, extra spaces and Unicode form. A person with two names can avoid this check.
- A saved grade is final.
- A grader can skip a pair, for example when its image is not on their machine. A skip hides the full pair until they reload the page or open another batch. Without this, a second offer of the pair would show that it needs two grades.
- While a pair is on offer, the API does not send the number of grades that need another person. A change of this number would also show that a pair needs two grades.
- Until the last grade is saved, the report shows only the number of saved grades. It shows no error count.

`AuditRepository` keeps the sample in the PostgreSQL tables `audit_samples` and `audit_items`, in the database of the [review queue](validation.md#human-review). [Local development](../development/local-development.md#grade-the-blind-audit) gives the steps and the routes.

## Statistical checks

| ID | Family | Measure | Pass rule | Effect |
|---|---|---|---|---|
| `error_rate_group_1` | Error rate | Errors in group 1 | Upper bound of the error rate ≤ `group_1.ceiling` | Blocks |
| `error_rate_group_2` | Error rate | Errors in group 2 | Upper bound of the error rate ≤ `group_2.ceiling` | Blocks |
| — | Rater agreement | Raw agreement and κ of the two grades | — | Reports |
| — | Language bias | Text-only check: accuracy of a model that does not see the image. Not implemented yet. | Upper bound of (Vietnamese − English accuracy − reference gap) ≤ gap limit. Use a bootstrap by leaf group. | Warns |
| — | Language bias | Pointwise mutual information (PMI) between the words of a question and its closed answer. Not implemented yet. | No word has a much higher PMI in Vietnamese than its English source | Warns |

**Error rate.** Both checks use a one-sided hypergeometric upper bound. It is exact for a sample without replacement from a batch of known size. Group 2 is often small, and a Wilson bound ignores that most of the group was graded. A group that was graded in full gives its exact error rate. An empty group passes.

A pair has an error if one of its graders reports an error. The bound is only as good as the graders. Errors that they do not see are not in it.

**Rater agreement.** κ is Fleiss' kappa for two grades, because different people grade different pairs. κ is `null` when all grades are the same. Read it together with the raw agreement: with few errors, κ can be low when the graders almost always agree. The agreement does not block the batch.

The text-only check tells if the translation shows the answer. PMI tells which words cause it. Compare Vietnamese with English, because bias in the English source is not a translation error. Do not calculate PMI for open answers or for rare words.

If a person edits a question to remove a bias, the edited pair goes through validation again. [Release](release.md#language-bias) does the two language bias checks again on all batches, where PMI has more data.

## Monitoring

These measures do not block a batch:

1. Disagreement between valid votes
2. Translation style
3. Question templates
4. Accuracy with shuffled images
5. Share of pairs that stay, by split, disease, and question type

## Batch report

The report records each gate run, also when a check stops the run early. It gives the reasons by `pair_id` and `group_id`.

Each gate run saves one `BatchGateReport` atomically to `api-runs/<mode>/<run_id>/gate-reports/<gate_run_id>.json`. The `gate_run_id` is `gate_` followed by an RFC 9562 UUIDv7, for example `gate_01a2ca90-e9df-7138-bda5-02bbec074c2a`. Reports from older versions used `gate_` followed by 12 hex characters; the API still reads them. The report fields are `gate_run_id`, `run_id`, `batch_id`, `created_at`, `status`, `counts_by_status`, `results`, and `agreement`.

| `status` | Condition, first match |
|---|---|
| `blocked` | A deterministic check fails or has no result. A batch where every pair was `rejected` is thus `blocked`. |
| `blocked` | The batch used all its samples, the pairs changed after the sample was drawn, or an upper bound is above its ceiling. |
| `ready_for_audit` | Grades are missing, the `audit` section is missing, or `REVIEW_DATABASE_URL` is not set. |
| `passed` | All deterministic checks pass, and both upper bounds are at or below their ceilings. |

A `passed` batch can contain errors that the graders found. The report lists these pairs, and a person corrects them before the release.

Each check adds one `GateResult`. Its fields are `gate_id`, `numerator`, `denominator`, `passed`, `reason`, `findings`, `notes`, `upper_bound`, and `ceiling`. `numerator` counts the offending pairs. In the error rate checks, `denominator` is the number of sampled pairs, and only these checks have `notes`, an `upper_bound` and a `ceiling`. `notes` gives the grader notes on pairs without an error. `passed` is `null` when the check did not run or has no result yet. While a sample waits for grades, its results already have a `ceiling`. The console uses this to show the audit button. `agreement` gives the number of pairs with two grades, the raw agreement and κ. Reports from before the blind audit have four results and no `agreement`. Each finding names a `pair_id`, a `group_id`, or neither, and gives a `reason`.

## Blocked batch

The previous release stays in place. A completed run cannot resume, and the first review decision is final. A corrected batch needs a new run.

The design for a corrected batch:

1. Correct or reject the pairs with errors. If the fault is in the input, correct it in calibration or in Phase 1.
2. Send the corrected pairs through [validation](validation.md) again.
3. Select the audit sample from the table below.
4. Create a new `gate_run_id`.
5. Do the full batch gate again.

| Data | Audit sample for the new run |
|---|---|
| Changed | Grade the changed part separately. Use the planned independent sample, or grade all of the changed part. |
| Not changed, and a sample exists | Keep the sample. |
| Not changed, and no sample exists | Draw the first sample. |

## Open decisions

1. Which value of κ or raw agreement is too low, and what happens then?
2. Who audits the unchanged pairs if the batch changes before the first sample?
3. Which ceilings and sample sizes fit the real error rate? The present ones are starting values.
4. What is the limit for the PMI difference between Vietnamese and English, and the minimum number of times that a word must occur?
