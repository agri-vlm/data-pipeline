"""Composition root of the calibration commands: `python -m src.calibration <step> --config <yaml> --run-id <id>`."""

import argparse
import asyncio
import logging
from collections.abc import Sequence
from contextlib import AsyncExitStack
from pathlib import Path

from src.app_config import PipelineConfig, app_config, load_pipeline_config
from src.calibration.service import CalibrationError, CalibrationService
from src.inference.model_factory import RoleModelConfig, build_models, build_providers


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m src.calibration", description="Offline calibration, one step.")
    parser.add_argument("command", choices=("refine", "grid", "final"))
    parser.add_argument("--config", type=Path, required=True, help="pipeline config with a calibration section")
    parser.add_argument("--run-id", required=True, help="name of the calibration run")
    options = parser.parse_args(arguments)
    logging.basicConfig(level=app_config.log.level, format="%(asctime)s %(levelname)-8s %(name)s: %(message)s")
    try:
        config = load_pipeline_config(options.config)
        print(asyncio.run(_run_step(options.command, config, options.run_id)))
    except CalibrationError as error:
        raise SystemExit(str(error)) from error


async def _run_step(command: str, config: PipelineConfig, run_id: str) -> str:
    if config.calibration is None:
        raise CalibrationError("The config needs the sections: calibration")
    candidates = {
        candidate.name: RoleModelConfig(model=candidate.model, settings=candidate.settings)
        for candidate in config.calibration.list_candidates()
    }
    providers = build_providers(config.providers, candidates, api_keys={"openai": app_config.openai.api_key})
    async with AsyncExitStack() as stack:
        for provider in providers.values():
            await stack.enter_async_context(provider)
        models = build_models(config.providers, candidates, providers)
        service = CalibrationService(config, models, app_config.pipeline.data_dir / "calibration", run_id)
        steps = {"refine": service.refine, "grid": service.grid, "final": service.final}
        return await steps[command]()


if __name__ == "__main__":
    main()
