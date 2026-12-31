# Validation

Validation checks each translated pair and selects one route: `PASS`, `REPAIR`, or `HUMAN`. A check that needs only one pair belongs here. A check that needs the full batch or a sample belongs in the [batch gate](batch-gate.md).

| Item | Value |
|---|---|
| Steps | `4`–`6` (diagram 4.3–4.6) |
| Input | Full artifact of `TranslatedPair` rows from [translation](translation.md#full-artifact) |
| Output | One `PairVerdict` for each `pair_id` and `attempt` |
| Next stage | [Batch gate](batch-gate.md) |
| Code | `backend/src/validation/`: `service.py`, `rules.py`, `judges.py`, `decision.py` |
| Status | Pair checks, routes and one repair are implemented. API runs support [human review](#human-review) with PostgreSQL. See the [module status](pipeline-overview.md#module-layout). |

## Steps

4. **Small batches.** Read the artifact in [small batches](translation.md#batches). If a small batch stops with an error, do only that batch again.
5. **Pair checks.** Do these checks in sequence:
   - `5.1` **Deterministic rules.** Each rule below is mandatory. If a rule fails, do not run the judges. An `added_label` warning is not a failure. The judges receive it.
   - `5.2` **Judges.** Three independent judges examine the pair. Each judge gives a vote and a reason. If the vote is "fail" and the correction is clear, the judge also gives the correction.
6. **`decide()`.** Code counts the votes. Use the first row that applies in [Routes](#routes-step-6).

## Rules (step 5.1)

| Rule ID | Rule (`5.1`) | The rule fails if | Severity |
|---|---|---|---|
| `input` | Input | The image or the translation is missing or not readable. The image check requires `validation.images_root`. | Blocking |
| `missing_label` | Label | A crop or disease name does not agree with the glossary. | Blocking |
| `added_label` | Added label | A Vietnamese term has no English source term in the corresponding field. | Warning |
| `number_mismatch` | Numbers | The English and Vietnamese numbers are different. | Blocking |
| `answer_type` | Answer type | The answer type is wrong. | Blocking |
| `leftover_english` | Language | A field has at least `translation_rules.min_english_words` listed English words. | Blocking |
| `answer_leak` | Answer leak | A diagnosis question contains its answer, or a different name for the answer. | Blocking |

When given the English-to-Vietnamese term list, `check_translation` flags a Vietnamese term whose English source form is missing from the corresponding source field. Check questions and answers separately. When several source terms share a translation, any matching source term accounts for it. A shorter term contained in a valid translation is ignored only at that location. Only `added_label` is a warning. Review it before deciding because synonyms and ambiguous words can trigger it.

Judge models must differ from the translation model unless `validation.allow_same_model_as_translation` is true. A provider error or malformed vote sends the pair to `HUMAN`.

## Routes (step 6)

| Order | Condition (`6`) | Route | `status` |
|---|---|---|---|
| 1 | A rule fails. | `HUMAN` | `pending` |
| 2 | A vote is missing or not valid. | `HUMAN` | `pending` |
| 3 | The number of "pass" votes is at least `validation.min_pass_votes`. Without this setting, all votes must be "pass". | `PASS` | `pass` |
| 4 | Each "fail" vote gives a clear correction, on attempt `1`. | `REPAIR` | `repair` |
| 5 | All other results. | `HUMAN` | `pending` |

- **`REPAIR`:** Save the reasons and the corrections from the judges, and keep the `pair_id`. Translate the pair again with this feedback, then return to step 5. Repair a pair one time only. If automatic repair is off, the pair keeps the `status` `repair`.
- **`HUMAN`:** The pair stays `pending`. API runs send the reason and the evidence to the [review queue](#human-review) when enabled. A reviewer [examines the pair](#human-review). Without `REVIEW_DATABASE_URL`, pairs stay pending and check `7.1` blocks the batch.

## Human review

Trial and production runs queue one `qa_validation` item for each pending pair. Calibration and direct stage calls use separate workflows.
The three judges check text. The reviewer can also inspect the image, the glossary terms and both attempts after a repair.

The API saves the automated verdicts and the chunk checkpoint before it queues work.
PostgreSQL identifies a translation review by its run, kind, target pair and attempt.
Each row also has a `seq` identity column. The API exposes it as `display_id`, for example `REV-0001`, so a reviewer can name an item without reading a UUID. Gaps in the sequence are expected: a rolled-back insert or a duplicate skipped by `ON CONFLICT DO NOTHING` still consumes a number.
Startup and resume recover missing items only from chunks with a saved checkpoint.
An interrupted chunk can leave verdicts on disk. Those pairs enter the queue after the run saves the chunk checkpoint.
If a queue insert fails, the run stops. The next queue read or read of a run with pending pairs retries recovery.
Recovery preserves existing decisions and makes no model calls.

| Action | Requirement | Result |
|---|---|---|
| Accept | The current translation passes the mandatory rules. | `accepted` |
| Edit | Change the Vietnamese question or answer. Both fields must have text. | `accepted` if the rules pass |
| Reject | Give a reason. | `rejected` |

Accept and Edit run the deterministic rules again with the original policy and glossary, but not the judges.
A blocking flag leaves the pair pending. A warning permits acceptance.
A policy mismatch prevents acceptance until the operator restores the original settings.
Human review never calls a model or starts another translation attempt.

The first decision closes the item. The database saves the reviewer ID, note, time and decision in one transaction.
For an edit, the same transaction saves the revised text and new rule flags.
The original translation, judge votes and verdict stay in the run folder.

The run summary and pair list apply the saved decisions on read. Resume and cancel return the same adjusted counts.
The checkpoint keeps the automated counts. A completed run can still contain pending pairs.
The [batch gate](batch-gate.md) counts rejections and excludes them from release. Accepted pairs belong to audit group 2.
See [local development](../development/local-development.md#review-translations) for the queue and API.

## Output record

A `PairVerdict` keeps all the fields of the `TranslatedPair` and adds these fields:

`policy_version`, `rule_flags`, `judges_skipped`, `judge_votes`, `route`, `status`, `validation_feedback`.

`validation_feedback` contains the reasons and corrections for a repair. The service saves each verdict in `validations.jsonl` in the [run folder](pipeline-overview.md#run-folders).

## Open decision

Does the language rule fail on one English word or only on a full sentence? The current rule flags a field with at least `translation_rules.min_english_words` listed English words.
