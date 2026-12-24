# Progress

### 2026-12-24 10:28 UTC+07:00 — Rule checks and one model config

| Commit | Change |
|---|---|
| `506a972` refactor(inference)!: build models with pydantic ai in one factory | Every model choice sits in one config file, and roles share one client per provider |
| `c321d75` feat(validation): flag mismatched numbers and leftover english | Two signs of a wrong translation are found without calling a model |

Check: 98 tests and all hooks passed on the last PR; no real model call.

### 2026-12-23 18:30 UTC+07:00 — OpenAI provider

| Commit | Change |
|---|---|
| `3d228c1` feat(inference): add the openai provider adapter | A role in the config can use an OpenAI model |

Check: 85 tests and all hooks passed on the PR; one real text request succeeded.

### 2026-12-23 17:58 UTC+07:00 — Question table for translators

| Commit | Change |
|---|---|
| `32461e4` feat(generation): export unique train questions for translator review | Translators review each unique training question once instead of every pair |
| `6c1be6b` docs: remove the okf metadata bundle | No tool read the bundle; `docs/README.md` is the only reading map |

Check: 72 tests and all hooks passed on `main`. The column names are not yet compared with the real source file.

### 2026-12-23 10:07 UTC+07:00 — Review console: start runs from selected data

| Commit | Change |
|---|---|
| `90e0387` feat(frontend): show saved run records in one table format | Only steps with a saved record appear; tables and states share one format |
| `f2f1adf` feat(frontend): add class distribution to dashboard and batches | Class counts are visible for source images and for a batch |
| `9e312e7` feat(frontend): add activity screen for dataset changes | Each change shows who made it, both values and the reason |
| `128e74d` feat(frontend): show service health on every screen | A silent service is visible before a run starts |
| `58a5574` feat(frontend): add source flow from file to schema | A new file is mapped to the label schema before ingestion |
| `6912d12` refactor(frontend): name runs after the lld v10 stages | Run names match the blocks of the design board |
| `77ebbf5` feat(frontend): start runs from selected data | No run starts until a person selects the data and the number of pairs |
| `ed827ea` feat(frontend): center search and group menu by data and review | Service health shows on the dashboard only; batches and glossary sit under Data, blind audit under Review |
| `e358c20` feat(frontend): group class tables by crop and frame every table | Crop and disease have their own columns; each crop shows its total |
| `1599322` feat(frontend): split translation from validation runs | Runs follow the pipeline order; a batch has a translation run, then a validation run |
| `76a7ce2` feat(frontend): add a source from an upload or a url | A person adds data with files or a Hugging Face link, not with a server path |
| `8ef5647` refactor(frontend): remove sample data and simulated runs | Lists are empty until the backend has endpoints; only the health check calls the API |

Check: every screen renders at each commit in a script with a stubbed page; the final version was used in a browser at 1440 px and 420 px. The screens hold no sample data and the backend is unchanged.
