# Translation

Translation loads the Gold EN pairs and translates each question and answer into Vietnamese.

| Item | Value |
|---|---|
| Steps | `1`–`3` (LLD v10 block 3) |
| Input | Gold EN from [Phase 1](ingestion.md), and the glossary |
| Output | One `TranslatedPair` for each pair and attempt |
| Next stage | [Validation](validation.md) |
| Code | `backend/src/translation/` |
| Status | Implemented for selected pairs in a joined English Parquet table. |

## Steps

1. **Load.** Select rows by `qa_id` from the table already joined on `image_id`. Reject missing or duplicate pairs.
2. **Groups and split.** Keep the group and the split from Phase 1. [Splits](ingestion.md#splits) gives the rules.
3. **Translate.** Before the first model call, check that the locked glossary has nonblank Vietnamese names for every distinct crop–disease combination in the selection. If any are missing, report them together and stop. Otherwise, translate each question and answer with the glossary.

If validation selects `REPAIR`, translate the pair again with the feedback. [Routes](validation.md#routes-step-6) gives the limit.

## Glossary

Set `glossary.path` and `glossary.version` in `backend/configs/default.yaml`. Relative paths start at the YAML file's directory. The default CSV is local to each checkout at `backend/data/glossary.csv`. Use UTF-8 and one row per canonical pair. For example:

```csv
crop,disease,crop_vi,disease_vi
tea,red leaf spot,chè,đốm lá đỏ
```

Review the Vietnamese names before locking a policy. Update the version whenever the names change. The coverage check verifies presence, not translation quality.

## Input record

Each Gold EN row becomes one `CuratedPair`:

| `CuratedPair` field | Gold EN field | Note |
|---|---|---|
| `pair_id` | `qa_id` | Does not change between attempts |
| `image_id` | `image_id` | Joins the QA table to the image table |
| `image_reference` | `image_id` | Logical image reference in the joined table |
| `group_id` | `split_group_id` | Same-leaf group |
| `split` | `split` | `train`, `validation`, `test`, or `held` |
| `question_type` | `question_category` | The answer leak rule reads the value `diagnosis` |
| `question_english`, `answer_english` | `question`, `answer` | English source text |
| `labels` | `crop`, `disease`, `category`, `severity` | Canonical labels for the glossary and the rules |

## Output record

A `TranslatedPair` keeps all the fields of the `CuratedPair` and adds these fields:

`run_id`, `batch_id`, `attempt` (`1` or `2`), `question_vietnamese`, `answer_vietnamese`.

Attempt 2 also records `repair_feedback` so an identical retry can reuse the repair.

## Running a selection

Set `models.translation`, `translation.source`, `translation.policy_version`, the prompt and the glossary in the pipeline YAML. The source path follows the same rule as the glossary path. Restart the local API after changes. The provider receives the English QA. Each field gets only the canonical crop and disease terms present in that field, matched as complete phrases without regard to case. Unmentioned labels stay local. Repair adds the previous Vietnamese text and feedback.

Send a JSON request to `POST /api/v1/translation`. The caller selects the batch and its members. Use actual QA IDs from the configured file.

```json
{"run_id":"run1","batch_id":"pilot","pair_ids":["P01","P02"]}
```

The response follows request order. The service maps `val` to `validation`, preserves category and severity strings, and translates from English even if a draft Vietnamese column exists. It pins the model, settings digest, prompt, source path, policy version and glossary digest in `data/runs/<run_id>/translation-policy.json`. Keep the source file immutable during the run.

Each completed call appends a row to `translations.jsonl` in that folder. Retry the same selection after a model failure. The service skips saved attempts. A group must stay in one split and batch across requests. Only one writer can use a run at a time.

For a repair, submit one previously translated ID in its original batch with feedback from validation.

```json
{"run_id":"run1","batch_id":"pilot","pair_ids":["P02"],"repair_feedback":"Correct the disease name."}
```

A different second repair returns HTTP 409. Validation, pilot approval and batch scheduling remain separate stages.
