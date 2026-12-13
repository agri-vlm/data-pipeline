"""Builds a model client for each pipeline role from its "<provider>/<model-id>" string in the pipeline config.

The factory instantiates provider adapters from `src/inference/llm.py` and wraps every client in
`src/inference/cache.py` (recording call metadata and cache-hit state), while the validation workflow selects
which non-cached pair traces to publish to MLflow (5% of PASS, 100% of REPAIR/HUMAN, one run per batch via
`MLFLOW_TRACKING_URI`). Stages receive a `TextModel` and never see a provider name.
The lifespan in src/main.py calls it once per role.
"""
