# Validation

Validation checks each translated pair and selects one route: `PASS`, `REPAIR`, or `HUMAN`. A check that needs only one pair belongs here. A check that needs the full batch or a sample belongs in the [batch gate](batch-gate.md).

| Item | Value |
|---|---|
| Steps | `4`–`6` (diagram 4.3–4.6) |
| Input | Full artifact of `TranslatedPair` rows from [translation](translation.md#full-artifact) |
| Output | One `PairVerdict` for each `pair_id` and `attempt` |
| Next stage | [Batch gate](batch-gate.md) |
| Code | `backend/src/validation/`: `service.py`, `rules.py`, `judges.py`, `decision.py` |
| Status | Pair checks, routes and one repair are implemented. [Human review](#human-review) is planned. See the [module status](pipeline-overview.md#module-layout). |

## Steps

4. **Small batches.** Read the artifact in [small batches](translation.md#batches). If a small batch stops with an error, do only that batch again.
5. **Pair checks.** Do these checks in sequence:
   - `5.1` **Deterministic rules.** Each rule below is mandatory. If a rule fails, do not run the judges. An `added_label` warning is not a failure. The judges receive it.
   - `5.2` **Judges.** Three independent judges examine the pair. Each judge gives a vote and a reason. If the vote is "fail" and the correction is clear, the judge also gives the correction.
6. **`decide()`.** Code counts the votes. Use the first row that applies in [Routes](#routes-step-6).

## Rules (step 5.1)

| Rule (`5.1`) | The rule fails if |
|---|---|
| Input | The image or the translation is missing or not readable. The image check requires `validation.images_root`. |
| Label | A crop or disease name does not agree with the glossary. |
| Numbers | The English and Vietnamese numbers are different. |
| Answer type | The answer type is wrong. |
| Language | A full sentence is still in English. |
| Answer leak | A diagnosis question contains its answer, or a different name for the answer. |

When given the English-to-Vietnamese term list, `check_translation` flags a Vietnamese term whose English source form is missing from the corresponding source field. Check questions and answers separately. When several source terms share a translation, any matching source term accounts for it. A shorter term contained in a valid translation is ignored only at that location. Review `added_label` before deciding because synonyms and ambiguous words can trigger it.

## Routes (step 6)

| Order | Condition (`6`) | Route | `status` |
|---|---|---|---|
| 1 | A rule fails. | `HUMAN` | `pending` |
| 2 | A vote is missing or not valid. | `HUMAN` | `pending` |
| 3 | The number of "pass" votes is at least `validation.min_pass_votes`. Without this setting, all votes must be "pass". | `PASS` | `pass` |
| 4 | Each "fail" vote gives a clear correction, on attempt `1`. | `REPAIR` | `repair` |
| 5 | All other results. | `HUMAN` | `pending` |

- **`REPAIR`:** Save the reasons and the corrections from the judges, and keep the `pair_id`. Translate the pair again with this feedback, then return to step 5. Repair a pair one time only. If automatic repair is off, the pair keeps the `status` `repair`.
- **`HUMAN`:** The pair stays `pending`. Planned: send the reason and the evidence to the [review queue](ingestion.md#held-images-and-review). A reviewer [examines the pair](#human-review).

## Human review

Status: planned. The code defines `accepted` and `rejected`, but no endpoint sets them.

The reviewer selects one result:

| Result | Next step |
|---|---|
| Accept | The `status` becomes `accepted`. The pair goes to the batch gate. |
| Edit | The edited text goes back to step `5.1`. |
| Reject | The `status` becomes `rejected`. The batch gate counts the pair, but the release does not contain it. |

## Output record

A `PairVerdict` keeps all the fields of the `TranslatedPair` and adds these fields:

`policy_version`, `rule_flags`, `judges_skipped`, `judge_votes`, `route`, `status`, `validation_feedback`.

`validation_feedback` contains the reasons and corrections for a repair. The service saves each verdict in `validations.jsonl` in the [run folder](pipeline-overview.md#run-folders).

## Open decisions

1. Do the judges see the image, or does only the reviewer see it?
2. After a reviewer edits a pair and the rules pass, do the judges vote again? If they do, the pair must not go to `REPAIR`, because a new translation replaces the edited text.
3. Where does the pipeline store the text that a reviewer edits?
4. Does the language rule fail on one English word or only on a full sentence? `rules.py` flags one word.
