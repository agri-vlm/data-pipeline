# Translation

Translation loads the Curated English pairs and translates each question and answer into Vietnamese. It saves all the translations in one full artifact, and validation reads this artifact.

| Item | Value |
|---|---|
| Steps | `1`–`3` (diagram 4.1–4.2) |
| Input | Curated English from [ingestion](ingestion.md), the glossary, and the [locked configuration](calibration.md#results) |
| Output | Full artifact with one `TranslatedPair` for each pair and attempt |
| Next stage | [Validation](validation.md) |
| Code | `backend/src/translation/` |
| Status | Implemented for selected pairs in a joined English Parquet table. |

## Steps

1. **Load.** Ingestion maps the selected rows of a joined English table to `CuratedPair` records and assigns them to [gate batches](#batches). Reject missing or duplicate pairs.
2. **Groups and split.** Keep the group and the split from Curated English. [Splits](ingestion.md#splits) gives the rules.
3. **Translate.** Load the term list once per selection. Match the English question and answer separately against the entire glossary. Send one pair per call, so that one pair cannot change the translation of a different pair. Keep the original labels in the saved record for validation.

If validation selects `REPAIR`, translate the pair again with the feedback from the judges. [Routes](validation.md#routes-step-6) gives the limit.

## Batches

There are two types of batch. They have different purposes:

| | Gate batch | Small batch |
|---|---|---|
| Purpose | The [batch gate](batch-gate.md) accepts or blocks it. | It is a unit of work. After an error, only this part runs again. |
| Content | The pilot batch, then one batch with all the other pairs | A small number of pairs from one gate batch |
| Division | By `group_id`, with all splits and crop–disease classes in the pilot batch | In the sequence of `pair_id` |
| Record | `batch_id` | Not in the `TranslatedPair` |

1. Set the `batch_id` of each pair before the first translation. Do not change it after that.
2. Keep all pairs of one `group_id` in the same gate batch.
3. Send the pilot batch through translation, validation, and the batch gate first. This finds a systematic error before the cost of the full run.
4. If the pilot batch passes, translate all the other pairs.
5. If the pilot batch shows that a prompt or a model must change, do the [calibration](calibration.md) again. Then translate the pilot batch again with the new `policy_version`.

The code does not divide pairs into gate batches yet. An [API run](pipeline-overview.md#api-runs) uses its `selection_id` as the `batch_id` of all its pairs. Its chunks are the small batches, in the sequence of the selection.

There are few gate batches because each one needs its own blind audit sample. The necessary sample size changes only a little with the size of the batch, so many batches need much more work from people.

## Full artifact

The artifact is `translations.jsonl` in the [run folder](pipeline-overview.md#run-folders). One run uses one `policy_version`.

1. Save each pair immediately after its translation. Do not wait for the end of the small batch.
2. If a run stops, continue with the same `run_id`. The run ignores each `pair_id` and `attempt` that the artifact contains.
3. Do not overwrite a translation. A repaired pair is a new row with `attempt` `2`.
4. Validation of a small batch starts when the artifact contains all pairs of that small batch. If validation stops, it reads the artifact again and does not translate again.

## Glossary

Set `glossary.path` and `glossary.version` in `backend/configs/default.yaml`. Relative paths start at the YAML file's directory. The default CSV is local to each checkout at `backend/data/glossary.csv`. Use UTF-8 with the following header and one English term per row.

```csv
source,target
downy mildew,sương mai
powdery mildew,phấn trắng
leaf,lá
```

For “Could this be downy mildew instead?” the question gets only the downy mildew entry. For “This is powdery mildew, not downy mildew” the answer gets both terms. Matching uses complete phrases after Unicode NFC normalization, case folding and whitespace normalization. Overlapping terms can both match. A field with no matches has no glossary key. A missing label in the CSV does not block translation.

The loader rejects empty files, blank values and duplicate normalized source terms. To migrate the old four-column CSV, stack the crop and disease translations into two columns, collapse identical mappings and resolve conflicting translations before use. Review the names and update the glossary version. Start a new run when the policy or glossary changes.

## Input record

Each Curated English row becomes one `CuratedPair`. The reader in `backend/src/ingestion/curated_pair.py` maps source columns before translation. Override only the names that differ under `translation.columns` in the existing YAML section. For example, a table with `id`, `q_en`, `a_en` and `plant` can use this mapping.

```yaml
columns:
  pair_id: id
  question_english: q_en
  answer_english: a_en
  crop: plant
```

Other columns keep the defaults below. The reader still requires image, group, split and label metadata for downstream checks. If `image_reference` is omitted, it uses the mapped image ID.

| `CuratedPair` field | Curated English field | Note |
|---|---|---|
| `pair_id` | `qa_id` | Does not change between attempts |
| `image_id` | `image_id` | Joins the QA table to the image table |
| `image_reference` | `image_id` | Logical image reference in the joined table |
| `group_id` | `split_group_id` | Same-leaf group |
| `split` | `split` | `train`, `validation`, `test`, or `held` |
| `question_type` | `question_category` | Preserved verbatim |
| `question_english`, `answer_english` | `question`, `answer` | English source text |
| `answer_type` | `answer_type` | Optional: `open`, `closed`, or empty. Validation uses it for the answer type rule. |
| `labels` | `crop`, `disease`, `category`, `severity` | Metadata retained for validation |

## Output record

A `TranslatedPair` keeps all the fields of the `CuratedPair` and adds these fields:

`run_id`, `batch_id`, `attempt` (`1` or `2`), `question_vietnamese`, `answer_vietnamese`.

Attempt 2 also records `repair_feedback` so an identical retry can reuse the repair.

## Running a selection

Set `translation.source`, `translation.policy_version`, the base prompt and the glossary in the pipeline YAML. The source path follows the same rule as the glossary path. Restart the local API after changes to the file. You can switch the translation prompt live on the [Prompts screen](../development/local-development.md#manage-prompts-and-production), and set `models.translation` in YAML or [choose the model on the console](pipeline-overview.md#model-choices). The provider receives the English QA. Each field gets only its matched glossary entries. Unmentioned labels stay local. Repair adds the previous Vietnamese text and feedback.

An [API run](pipeline-overview.md#api-runs) translates a confirmed selection from its dataset snapshot. To translate pairs of the configured source without validation, send a JSON request to `POST /api/v1/translation`. The caller selects the batch and its members. Use actual QA IDs from the configured file.

```json
{"run_id":"run1","batch_id":"pilot","pair_ids":["P01","P02"]}
```

The response follows request order. The service maps `val` to `validation`, preserves category and severity strings, and translates from English even if a draft Vietnamese column exists. It pins the model, settings digest, prompt, source path, policy version and glossary digest in `translation-policy.json` in the [run folder](pipeline-overview.md#run-folders). Keep the source file immutable during the run. If saved translations exist and the policy file is missing, resume and repair return HTTP 409 without calling the model or changing the saved rows. Start a new run with a new ID.

Each completed call appends a row to `translations.jsonl` in that folder. Retry the same selection after a model failure. The service skips saved attempts. A group must stay in one split and batch across requests. Only one writer can use a run at a time. `POST /api/v1/validation` returns HTTP 409 while translation writes the same run.

For a repair, submit one previously translated ID in its original batch with feedback from validation.

```json
{"run_id":"run1","batch_id":"pilot","pair_ids":["P02"],"repair_feedback":"Correct the disease name."}
```

A different second repair returns HTTP 409. This endpoint does not validate the pairs. The code has no pilot approval or batch scheduling.

## Testing with the OpenAI Batch API

The local endpoint processes selected pairs sequentially. It does not submit a provider batch. For small interactive tests, send the desired IDs to the local endpoint and reuse the same run and batch IDs on retry.

For an offline [Batch API](https://developers.openai.com/api/docs/guides/batch) test, build one `/v1/responses` request per pair. Use the configured prompt and model. Send `question_english` and `answer_english`. Include `question_glossary` or `answer_glossary` only when the corresponding text matches [glossary terms](#glossary). Use `VietnamesePair.model_json_schema()` for structured output. Keep a local mapping from unique `custom_id` values to pair IDs.

Check completion and failures before scoring. Join responses by `custom_id` because output order can change. Validate each response with `VietnamesePair.model_validate_json` and compare the two fields separately with the source. Review possible added terms manually, including synonyms and shorter terms inside a longer phrase.

### Smoke test on 100 training pairs

The `draft-3` policy used the `terms-1` glossary and GPT-6 Luna with low reasoning effort. The selection included the previous 50 training pairs plus 50 more, with distinct questions and leaf groups. Both runs used the same IDs, instructions and JSON payloads. The direct run used the application's Pydantic AI agent. The offline run used the Responses API with a JSON schema.

| Observation | Direct, sequential | OpenAI Batch API |
|---|---:|---:|
| Valid pairs | 100/100 | 100/100 |
| Elapsed time | 126.74 s | 1,049 s including queue time |
| Input tokens | 26,000 | 24,800 |
| Output tokens | 12,514 | 13,734 |
| Pairs flagged for possible added terms | 11 | 12 |
| Questions flagged for possible added terms | 0 | 1 |

The batch translation of one comparison question named the correct diagnosis even though the source question mentioned only the alternative. The direct translation kept it implicit. Both runs passed number and leftover-English checks. Reviewing the 11 direct warnings found ambiguous terms and paraphrases, including the crop name `bầu` inside `hình bầu dục` (“oval”). These results do not establish a quality difference between transports. Model responses can vary, and the output formats differed. Repeating the direct request reused all saved attempts.

## Open decisions

1. If pairs have the same text and labels, does the pipeline translate them one time and use the result for all of them? This decreases the cost and keeps the translations the same, but one error then applies to all these pairs. It is possible only if the translation does not use the image.
2. What are the sizes of the pilot batch and of a small batch?
3. How are the calls sent to the model? [Issue #7](https://github.com/agri-vlm/data-pipeline/issues/7) decides this.
