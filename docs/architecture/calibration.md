# Calibration

Calibration refines the prompts, selects one combination of models, tests it on held-out data, and locks the configuration. It runs offline. Run it again when a model or a prompt changes.

| Item | Value |
|---|---|
| Steps | `C1`–`C4` (diagram 3.1–3.5) |
| Input | Calibration subset: reviewed images and QA pairs from Curated English. Also the glossary. |
| Output | Locked configuration with a `policy_version`, and the Calibration Report |
| Used by | [Translation](translation.md), [validation](validation.md), and the [batch gate](batch-gate.md) |
| Code | `backend/src/calibration/` |
| Status | Design. See the [module status](pipeline-overview.md#module-layout). |

## Before the first trial

Fix these items:

1. Rules
2. Thresholds
3. Sample plan
4. Plan for repeat reviews

## Steps

| Step | Action | Pass rule |
|---|---|---|
| `C1` | Collect reviewed images and QA pairs from all splits and question types. | — |
| `C1` | Remove the held-out set first. Then make the tuning folds with GroupKFold on `group_id`. | — |
| `C2` | [Refine the prompts](#prompt-refinement) on small samples from the tuning folds. Then do not change them. | Fleiss' kappa ≥ agreement floor |
| `C2` | Do a [grid search](#grid-search) on the tuning folds. | — |
| `C3` | Measure the precision and recall of each model and of the full system. Report planted errors separately. | Lower confidence bound of recall ≥ recall floor |
| `C3` | Grade translations blind. Measure translation errors, missed errors, and the repair success rate. | Upper confidence bound of missed errors ≤ missed error ceiling |
| `C3` | Measure the cost with repairs, the latency of each fold, and the number of `HUMAN` pairs. | `HUMAN` pairs are within the budget |
| `C3` | Compare two rules for `PASS`: all three votes, and two of three votes. | Upper confidence bound of missed errors ≤ missed error ceiling |
| `C3` | Remove two judges and compare the results with a paired bootstrap. | Changes in recall and missed errors are within the margin |
| `C3` | From the combinations that pass, select the one with the lowest cost. This is the candidate. Record why it was selected: recall, missed errors, cost, and confidence intervals. | — |
| `C4` | Open the held-out set one time. Compare the candidate with the baseline in a paired bootstrap by leaf group. | Confidence intervals of the changes in recall and missed errors meet the criterion that was fixed before the test |
| `C4` | Give planted errors to the text-only check, which does not see the image. | Share of the planted errors that the check finds ≥ detection floor |
| `C4` | Measure the reference gap: text-only accuracy in Vietnamese minus English, on clean pairs. | — |

## Prompt refinement

1. Take a small sample from the tuning folds. Do not use the held-out set.
2. Translate the sample. The three judges vote on each pair.
3. Calculate Fleiss' kappa for the votes of the three judges.
4. A person grades the same sample. The judges can agree and all be wrong, so a high kappa is not sufficient.
5. If the kappa is low or the person finds errors, correct the prompts and start again with a new sample.
6. If the kappa is high and the grades are good, use these prompts for the grid search.

This applies to the translation prompt, the repair prompt, and the judge prompt. [ViLegalNLI](https://arxiv.org/pdf/2605.00116) uses the same method: 50 samples in each round, six rounds, and a floor of 0.85. These numbers are a reference, not our thresholds.

## Grid search

One combination has these parts:

| Part | Values |
|---|---|
| Models | One model translates. Three other models judge. The translation model is not a judge. |
| `top_p`, `top_k` | The values to try, if the model has the setting |

Test each combination on all tuning folds. All combinations use the same folds.

## Results

| Result | Action |
|---|---|
| No candidate | Stop. Do not open the held-out set. Do not lock a configuration. |
| A `C4` rule fails | Do not lock a configuration. Use a new held-out set for the next calibration. |
| All `C4` rules pass | Lock the configuration with a `policy_version`. |

A `policy_version` locks the models, prompts, glossary, rules, thresholds, sample plan, and reference gap. Translation, validation, and the batch gate use the same `policy_version`.

The Calibration Report records each round of prompt refinement, the sample sizes, the results of each fold, and the confidence intervals.

## Open decisions

1. What is the baseline?
2. Do the recall floor and the missed error ceiling also apply to the held-out set? LLD v10 tests only the change from the baseline there.
3. Who plants the errors, and how many? What happens if two judges are not necessary?
4. Which models refine the prompts, before the grid search selects the models?
5. What is the agreement floor, and how many pairs are in one sample?
