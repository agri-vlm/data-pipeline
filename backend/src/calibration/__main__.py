"""Run a calibration step with the same YAML as the API or an explicit override."""

import argparse
import asyncio
import logging
from collections.abc import Sequence
from contextlib import AsyncExitStack
from pathlib import Path

from src.app_config import PipelineConfig, app_config, load_pipeline_config
from src.calibration.run_directory import RunDirectory
from src.calibration.schema import CalibrationError
from src.calibration.service import CalibrationService
from src.inference.model_factory import MissingApiKeyError, build_models, build_providers
from src.settings.resolve import resolve_saved_settings
from src.settings.store import SettingsStore


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m src.calibration", description="Offline calibration, one step.")
    parser.add_argument("command", choices=("refine", "grid", "final"))
    parser.add_argument("--config", type=Path, help="override the pipeline YAML selected by PIPELINE_CONFIG_PATH")
    parser.add_argument("--run-id", required=True, help="name of the calibration run")
    options = parser.parse_args(arguments)
    try:
        config = load_pipeline_config(options.config)
        logging.basicConfig(level=config.app.log_level, format="%(asctime)s %(levelname)-8s %(name)s: %(message)s")
        print(asyncio.run(_run_step(options.command, config, options.run_id)))
    except (CalibrationError, MissingApiKeyError) as error:
        raise SystemExit(str(error)) from error


async def _run_step(command: str, config: PipelineConfig, run_id: str) -> str:
    if config.calibration is None:
        raise CalibrationError("The config needs the sections: calibration")
    # Use the saved settings when they fit this YAML, as the API does.
    env_keys = {"openai": app_config.openai.api_key}
    config, api_keys = resolve_saved_settings(config, SettingsStore(config.app.data_dir / "settings"), env_keys)
    candidates = config.calibration.build_roles()
    providers = build_providers(config.providers, candidates, api_keys=api_keys)
    async with AsyncExitStack() as stack:
        for provider in providers.values():
            await stack.enter_async_context(provider)
        models = build_models(config.providers, candidates, providers)
        directory = RunDirectory(config.app.data_dir / "calibration", run_id)
        service = CalibrationService(config, models, directory)
        steps = {"refine": service.refine, "grid": service.grid, "final": service.final}
        return await steps[command]()


if __name__ == "__main__":
    main()
