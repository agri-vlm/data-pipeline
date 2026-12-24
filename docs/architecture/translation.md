# Translation

Translation loads the Gold EN pairs and translates each question and answer into Vietnamese.

| Item | Value |
|---|---|
| Steps | `1`–`3` (LLD v10 block 3) |
| Input | Gold EN from [Phase 1](ingestion.md), and the glossary |
| Output | One `TranslatedPair` for each pair and attempt |
| Next stage | [Validation](validation.md) |
| Code | `backend/src/generation/` |
| Status | Design. See the [module status](pipeline-overview.md#module-layout). |

## Steps

1. **Load.** Join each question and answer to its image by `image_id`. The optional step `1b` generates more pairs for the `train` split only.
2. **Groups and split.** Keep the group and the split from Phase 1. [Splits](ingestion.md#splits) gives the rules.
3. **Translate.** Translate the question and the answer with the glossary. Add the applicable flags to `translation_flags`.

| Translation flag | Condition |
|---|---|
| `rare_disease` | The disease is rare. |
| `low_confidence` | The confidence in the translation is low. |
| `unseen_term` | A crop or disease name is not in the glossary. |

If validation selects `REPAIR`, translate the pair again with the feedback. [Routes](validation.md#routes-step-6) gives the limit.

## Input record

Each Gold EN row becomes one `CuratedPair`:

| `CuratedPair` field | Gold EN field | Note |
|---|---|---|
| `pair_id` | `qa_id` | Does not change between attempts |
| `image_id` | `image_id` | Joins the QA table to the image table |
| `image_reference` | `TBD` | Location of the image |
| `group_id` | `split_group_id` | Same-leaf group |
| `split` | `split` | `train`, `validation`, `test`, or `held` |
| `question_type` | `question_category` | The answer leak rule reads the value `diagnosis` |
| `question_english`, `answer_english` | `question`, `answer` | English source text |
| `labels` | `crop`, `disease`, `category`, `severity` | Canonical labels for the glossary and the rules |

## Output record

A `TranslatedPair` keeps all the fields of the `CuratedPair` and adds these fields:

`run_id`, `batch_id`, `attempt` (`1` or `2`), `question_vietnamese`, `answer_vietnamese`, `translation_flags`.

## Open decisions

1. How do the Gold EN values map to LLD v10? Gold EN has the split `val`, the severity `UNKNOWN`, and category names other than `diagnosis`.
2. Does `CuratedPair` keep `answer_type`? The answer type rule and the merge check need it.
3. Does `CuratedPair` keep the audit fields `orig_split`, `label_suspect`, `quality_flags`, `low_res`, `cognitive_level`, and `q_mentions_label`?
4. Does Gold EN change to `GoldQARecord`? It uses `qa_id`, `split_group_id`, and `question_category` now.
