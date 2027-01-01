<!--
Write the PR title and body in English. Example title: feat(inference): connect AI model by selected name
Use short sentences with one idea each. Use a numbered list for more than three items.
-->

## Summary

<!-- What does this PR change and why? Write "Closes #4" when it finishes the issue, or "Refs #3" when work remains. -->

Closes #

## Changes

| Area | Change |
|---|---|
|  |  |

## Verification

<!--
Add one row for each AC in the issue. Use one of three values in the Status column:
Verified: run and observed.
Inferred: not run, based on code inspection only.
Not tested: state the reason in the Result column.
-->

| Item | Command or check | Status | Result |
|---|---|---|---|
| Hooks and tests | `uv run pre-commit run --all-files` and `uv run pytest` in `backend/` |  |  |
| AC 1 |  |  |  |

## Configuration and data

<!-- State what changed. If a model, prompt, glossary or threshold changed, note which cached results or calibrations are invalidated. -->

| Item | Changed? | Details |
|---|---|---|
| Model, prompt, glossary or threshold | No |  |
| Data schema or columns | No |  |

## Risks and rollback

| Risk | Impact | Rollback |
|---|---|---|
|  |  | Revert squash commit |
