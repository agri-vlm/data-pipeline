"""Remove the files of deleted datasets that no run uses."""

import argparse
import logging
from collections.abc import Sequence
from pathlib import Path

from src.app_config import PipelineConfig, load_pipeline_config
from src.calibration.calibration_runs import CalibrationRuns
from src.datasets.service import CleanupResult, DatasetService
from src.datasets.store import DatasetConflict, DatasetStore
from src.ingestion.curated_pair import CuratedColumns
from src.runs.checkpoints import Checkpoints


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m src.datasets", description="Clean up deleted datasets.")
    parser.add_argument("command", choices=("cleanup",))
    parser.add_argument("--config", type=Path, help="override the pipeline YAML selected by PIPELINE_CONFIG_PATH")
    options = parser.parse_args(arguments)
    try:
        config = load_pipeline_config(options.config)
        logging.basicConfig(level=config.app.log_level, format="%(asctime)s %(levelname)-8s %(name)s: %(message)s")
        result = _cleanup(config)
        for dataset_id in result.removed:
            print(f"Removed {dataset_id}")
        for dataset_id, reason in result.kept.items():
            print(f"Kept {dataset_id}: {reason}")
        if not result.removed and not result.kept:
            print("No deleted datasets.")
    except DatasetConflict as error:
        raise SystemExit(str(error)) from error


def _cleanup(config: PipelineConfig) -> CleanupResult:
    """Build the collaborators like main.py does, then remove the unused files."""
    columns = config.translation.columns if config.translation else CuratedColumns()
    service = DatasetService(
        DatasetStore(config.app.data_dir / "datasets", columns),
        Checkpoints(config.app.data_dir / "api-runs"),
        CalibrationRuns(config.app.data_dir / "calibration"),
    )
    return service.remove_unused()


if __name__ == "__main__":
    main()
