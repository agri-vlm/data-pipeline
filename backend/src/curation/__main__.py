"""Run the Phase 1 curation steps with the pipeline YAML."""

import argparse
import importlib
import logging
from collections.abc import Sequence
from pathlib import Path

from src.app_config import load_pipeline_config
from src.curation.workspace import CurationError, Workspace

# Each module loads only when its step runs: link, score and check need the image models.
STEPS = {
    "clean": "src.curation.clean",
    "deduplicate": "src.curation.deduplicate",
    "link": "src.curation.link",
    "score": "src.curation.score",
    "split": "src.curation.split",
    "select": "src.curation.selection",
    "export": "src.curation.export",
    "check": "src.curation.checks",
    "release": "src.curation.release",
}


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m src.curation", description="Curate the English QA pairs.")
    parser.add_argument("steps", nargs="+", choices=(*STEPS, "all"), help="steps to run, in this order")
    parser.add_argument("--config", type=Path, help="override the pipeline YAML selected by PIPELINE_CONFIG_PATH")
    parser.add_argument("--skip-leakage", action="store_true", help="skip the leakage check; the build then fails")
    options = parser.parse_args(arguments)
    config = load_pipeline_config(options.config)
    logging.basicConfig(level=config.app.log_level, format="%(asctime)s %(levelname)-8s %(name)s: %(message)s")
    if config.curation is None:
        raise SystemExit("The config needs the sections: curation")
    workspace = Workspace(config.curation)
    try:
        for step in STEPS if "all" in options.steps else options.steps:
            module = importlib.import_module(STEPS[step])
            if step != "check":
                module.run(workspace)
            elif not module.run(workspace, skip_leakage=options.skip_leakage):
                raise SystemExit("A check failed. Read gates_report.json in the release folder.")
    except (CurationError, FileNotFoundError) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()
