# Validation

Validation checks each translated pair and selects one route: `PASS`, `REPAIR`, or `HUMAN`.

| Item | Value |
|---|---|
| Steps | `4`–`6` (LLD v10 block 4) |
| Input | `TranslatedPair` from [translation](translation.md) |
| Output | One `PairVerdict` for each `pair_id` and `attempt` |
| Next stage | [Batch gate](batch-gate.md) |
| Code | `backend/src/validation/`: `service.py`, `rules.py`, `decision.py` |
| Status | Design. See the [module status](pipeline-overview.md#module-layout). |

## Steps

4. **Batch.** A batch holds `N` translated pairs.
5. **Pair checks.** Do these checks in sequence:
   - `5.1` **Rules.** The rules are deterministic, and each rule below is mandatory. If a rule fails, do not run the judges or Jev.
   - `5.2` **Judges.** Three independent judges vote on the pair.
   - `5.3` **Jev.** Jev reads the pair, the votes, the flags, and the image. The image can show an error, but it is not a reason to pass a pair.
6. **`decide()`.** Use the first row that applies in [Routes](#routes-step-6).

## Rules (step 5.1)

| Rule (`5.1`) | The rule fails if |
|---|---|
| Input | The image or the translation is missing or not readable. |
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
| 2 | A vote is missing or not valid. | `TBD` | `TBD` |
| 3 | Jev gives no valid verdict, or the verdict is `need_human`. | `HUMAN` | `pending` |
| 4 | The verdict is `fixable` on attempt `1`. | `REPAIR` | `repair` |
| 5 | The verdict is `fixable` on attempt `2`. | `HUMAN` | `pending` |
| 6 | The verdict is `ok`. | `PASS` | `pass` |

- **`REPAIR`:** Save the feedback from Jev and keep the `pair_id`. Translate the pair again with the feedback, then return to step 5. Repair a pair one time only.
- **`HUMAN`:** Send the reason and the evidence to the [review queue](ingestion.md#held-images-and-review). The reviewer accepts, edits and accepts, or rejects the translation. The `status` becomes `accepted` or `rejected`.

## Output record

A `PairVerdict` keeps all the fields of the `TranslatedPair` and adds these fields:

`rule_flags`, `judge_votes`, `visual_verdict`, `repair_feedback`, `status`.

## Open decisions

1. What is the route for a missing or not valid vote? Without a route, the pair fails `7.1`.
2. Where does the pipeline store the text that a reviewer edits?
3. How does a reviewer override a false rule failure? The batch gate runs the rules again and blocks the batch.
4. Does the language rule fail on one English word or only on a full sentence? `rules.py` flags one word.
