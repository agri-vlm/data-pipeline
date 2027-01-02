# Calibration

Calibration refines the prompts, selects one combination of models, tests it on held-out data, and locks the configuration. The console and CLI run the same steps. Run it again when a model or a prompt changes.

| Item | Value |
|---|---|
| Steps | `C1`–`C4` (diagram 3.1–3.5) |
| Input | Calibration subset: reviewed images and QA pairs from Curated English. Also the glossary. |
| Output | Locked configuration with a `policy_version`, and the Calibration Report |
| Used by | [Translation](translation.md), [validation](validation.md), and the [batch gate](batch-gate.md) |
| Code | `backend/src/calibration/` |
| Status | The commands and API are available. A smoke test with one real model in every role finished all steps. No configuration is locked for real use. Some checks are [not measured](#not-measured-yet). |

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
| `C4` | Open the held-out set one time. Measure recall and missed errors. Compare the candidate with the baseline in a paired bootstrap by leaf group. | The recall floor and the missed error ceiling apply as in `C3`. Confidence intervals of the changes in recall and missed errors meet the criterion that was fixed before the test |
| `C4` | Give planted errors to the text-only check, which does not see the image. | Share of the planted errors that the check finds ≥ detection floor |
| `C4` | Measure the reference gap: text-only accuracy in Vietnamese minus English, on clean pairs. | — |

## Commands

Each step is one command. [Local development](../development/local-development.md#run-calibration) tells how to run them.

| Command | Steps | Grading sheets | Stops without a result when |
|---|---|---|---|
| `refine` | `C2`, one round for the current prompts | `refine-round-<n>.csv` | The grid already started |
| `grid` | `C2` grid search and `C3` | `grid.csv` | No round passed with exactly the current prompts |
| `final` | `C4` | `final.csv` | There is no candidate, or held-out is open for another candidate |

A command does its model runs, writes a grading sheet, and stops. A person writes `yes` or `no` in the `has_error` column. The same command run again reads the grades and finishes the step.

The [review console](../development/local-development.md#frontend) uses the following routes under `/api/v1/calibration`.

| Request | Result |
|---|---|
| `GET /{run_id}` | Read the step, status, report and round result. A new ID starts no work. The API returns HTTP 409 while a step runs. |
| `POST /{run_id}/{step}` | Send `{}` as JSON to start or resume `refine`, `grid` or `final`. The request waits for the step. |
| `PUT /{run_id}/grades` | Submit the sheet revision and one grade per item. Each grade has `item_id`, boolean `has_error` and nullable `note`. |

The run state has two extra fields for the console. `result_pending` is true when all grades are saved and the next step action calculates the result from saved responses. It causes no new model calls. `round_result` holds the result of the current refine round: `passed`, `kappa`, `raw_agreement` and the `agreement_floor` it was measured against.

To use an imported sample, add `?selection_id=<confirmed_id>` to the first Refine request.
The API divides only the confirmed pairs into tuning folds and held-out groups.
It saves the selection ID and reuses it on subsequent requests. A different selection requires a new run ID.
Without a selection, a new run reads the configured source. Reopen a sampled run through the API or console.

While the status is `waiting_for_grades`, the response includes the blind sheet and hides the candidate and report.
The API rejects stale sheets and requests for the wrong step with HTTP 409.

Calibration writes each run to `<app.data_dir>/calibration/<run_id>/`.

| File | Content |
|---|---|
| `report.md` | Calibration Report. A stopped command also writes it. |
| `locked.yaml` | Locked configuration. It exists only when all `C4` rules pass. |
| `state.json` | Pinned hashes, sample division, rounds (with prompts and models), and results |
| `held-out.json` | Marker that held-out is open, with the candidate hash |
| `responses.jsonl` | Each paid model response. A rerun reads it and does not pay again. |
| `runs/` | Translation and validation files of each combination |

### Active policy

The `locked` status identifies a tested policy. Final records the SHA-256 digest of `locked.yaml` in `state.json`.
You can activate a verified `locked.yaml` in two ways:

1. **Live from the console:** Select **Activate for production** on the **Calibration** or **Prompts** screen (`POST /api/v1/prompts/production/activate`). The API verifies the lock, saves `active_locked_run_id` in `<app.data_dir>/prompts/active.json`, and swaps the runtime without a restart.
2. **At startup:** Set `PIPELINE_CONFIG_PATH` to that exact `locked.yaml` in its original run directory and restart the API.

Both paths run the same verification checks. A policy is ineligible when its `locked.yaml` digest does not match `state.json`, `final.failures` is not empty, the locked `models` or calibration candidates repeat a model, or the glossary digest changed.
If a console-activated lock fails verification or lacks a required API key on restart, the API starts with production off and reports the reason on `/api/v1/prompts`.

While console production is active, the locked models and prompts win over `settings/model-choices.json`.
Saving new [model choices](pipeline-overview.md#model-choices) or switching to a different prompt turns console production off immediately.
Deactivating production clears `active_locked_run_id`, restores the saved `model-choices.json` selections, and returns to the YAML prompts.
When the startup YAML is itself a `locked.yaml`, choosing models or prompts that differ from the lock turns production off until you select the locked models and prompts again.

While a policy is active, each [API run](pipeline-overview.md#api-runs) verifies the glossary again before each stage of a chunk. This includes trial runs.
Direct requests to `/translation` and `/validation` do not check the active policy.
On the calibration CLI, passing `--config PATH` bypasses console-activated production and console prompt overrides so the command runs against the chosen YAML file.

### How the code applies the steps

- The run pins the calibration settings, rules, glossary, source data, provider settings, and sample division. A change stops the run. Only the prompts can change, and only before the first `grid`.
- Runs under the same calibration folder share a lock when they reserve held-out groups. If the lock is busy, retry `final`. If another run already reserved a group, start a new run.
- Each command scans the response file one line at a time. A temporary SQLite index locates each response by byte offset. The command discards the index when it exits.
- Calibration stops if it cannot clear a combination's folder. Old attempts would hide calls and reduce the reported cost. Check the reported path and retry the command.
- A provider error stops the command. Run it again. Invalid translator output rejects the combination.
- The baseline needs all three votes. Equal judges vote independently.
- `allow_same_model: true` lets one model fill several roles. The three judges stay different candidates. Use it only for a smoke test: the report says that the result is not evidence for a choice of models.
- The `grid` plants errors in one correct translation of each pair and reports the recall of each judge for each kind.
- A rate with no data passes only a threshold that asks for nothing. For example, a recall with no errors passes only a floor of 0.
- The held-out test applies the recall floor, the missed error ceiling, and the two margins against the baseline. The margins use a paired bootstrap by leaf group with one-sided 95% bounds.
- The judge metrics show each judge alone on the first translations that it voted on. A pair that a blocking rule stopped has no vote. The system metrics count it as caught.
- Latency is the sum of the call latencies. Parallel judge calls count one after the other.
- Paths in `locked.yaml` are relative to its folder. Change them when you move the file.
- The lock includes only the `app` fields set in the input YAML. Environment values and saved prices stay local.

## Not measured yet

1. Comparison without two of the judges (`C3`)
2. Text-only check, which does not see the image
3. Reference gap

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
2. Who plants the errors, and how many? What happens if two judges are not necessary?
3. Which models refine the prompts, before the grid search selects the models?
4. What is the agreement floor, and how many pairs are in one sample?
