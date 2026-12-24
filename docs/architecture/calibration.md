# Calibration

Calibration selects one combination of models, tests it on held-out data, and locks the configuration. It runs offline. Run it again when a model or a prompt changes.

| Item | Value |
|---|---|
| Steps | `C1`–`C4` (LLD v10 block 2) |
| Input | Reviewed images and QA pairs |
| Output | Locked configuration with a `policy_version`, and the Calibration Report |
| Used by | [Translation](translation.md), [validation](validation.md), and the [batch gate](batch-gate.md) |
| Code | `backend/src/calibration/` |
| Status | Design. See the [module status](pipeline-overview.md#module-layout). |

## Before the first trial

Fix these items:

1. Translation prompt and repair prompt
2. Rules
3. Thresholds
4. Sample plan
5. Plan for repeat reviews

## Steps

| Step | Action | Pass rule |
|---|---|---|
| `C1` | Collect reviewed images and QA pairs from all splits and question types. | — |
| `C1` | Remove the held-out set first. Then make the tuning folds with GroupKFold on `group_id`. | — |
| `C2` | Try each combination on the tuning folds. Keep Jev and three independent judges. Do not use the translation model as a judge. | — |
| `C3` | Measure the precision and recall of each model and of the full system. Report planted errors separately. | Lower confidence bound of recall ≥ recall floor |
| `C3` | Grade translations blind. Measure translation errors, missed errors, and the repair success rate. | Upper confidence bound of missed errors ≤ missed error ceiling |
| `C3` | Measure the cost with repairs, the latency of each fold, and the number of `HUMAN` pairs. | `HUMAN` pairs are within the budget |
| `C3` | Remove two judges and compare the results with a paired bootstrap. | Changes in recall and missed errors are within the margin |
| `C3` | From the combinations that pass, select the one with the lowest cost. This is the candidate. | — |
| `C4` | Open the held-out set one time. Compare the candidate with the baseline in a paired bootstrap by leaf group. | Confidence intervals of the changes in recall and missed errors meet the criterion that was fixed before the test |
| `C4` | Give planted errors to the text-only check, which does not see the image. | Share of the planted errors that the check finds ≥ detection floor |
| `C4` | Measure the reference gap: text-only accuracy in Vietnamese minus English, on clean pairs. | — |

## Results

| Result | Action |
|---|---|
| No candidate | Stop. Do not open the held-out set. Do not lock a configuration. |
| A `C4` rule fails | Do not lock a configuration. Use a new held-out set for the next calibration. |
| All `C4` rules pass | Lock the configuration with a `policy_version`. |

A `policy_version` locks the models, prompts, glossary, rules, thresholds, sample plan, and reference gap. Translation, validation, and the batch gate use the same `policy_version`.

The Calibration Report records the sample sizes, the results of each fold, and the confidence intervals.

## Open decisions

1. What is the baseline?
2. Do the recall floor and the missed error ceiling also apply to the held-out set? LLD v10 tests only the change from the baseline there.
3. Who plants the errors, and how many? What happens if two judges are not necessary?
