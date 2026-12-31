"""Read the saved model choices, hold them, and apply a save to the runtimes."""

import logging
from collections.abc import Mapping

from src.app_config import PipelineConfig
from src.pipeline.runtime import PipelineRuntimes
from src.settings.schema import ModelsSettings, ModelsSettingsInput, RoleChoice
from src.settings.store import SettingsStore

logger = logging.getLogger(__name__)


class ActiveRuns(Exception):
    """A save the API refuses with 409 while runs are active. The message lists the run IDs."""

    def __init__(self, run_ids: list[str]) -> None:
        super().__init__(", ".join(run_ids))


class SettingsService:
    """Hold the valid model choices and apply them to the YAML config."""

    def __init__(self, yaml_config: PipelineConfig, store: SettingsStore, runtimes: PipelineRuntimes) -> None:
        self._yaml_config = yaml_config
        self._store = store
        self._runtimes = runtimes
        self._choices: dict[str, str] = {}

    def load_config(self) -> PipelineConfig:
        """Read the saved choices once. Skip a gone role or option with one warning."""
        choices = {}
        for role, option in self._store.load_choices().items():
            if role not in self._role_names() or option not in self._yaml_config.model_options:
                logger.warning("Skip the saved choice of %s (%s): it is no longer in the YAML file.", role, option)
                continue
            choices[role] = option
        self._choices = choices
        return self._apply_choices(choices)

    def read_models(self) -> ModelsSettings:
        """Assemble the option names and the roles that the console shows."""
        roles = []
        for name in self._role_names():
            model = self._yaml_config.models.get(name)
            choice = self._choices.get(name)
            roles.append(RoleChoice(role=name, choice=choice, yaml_model=model.model if model else None))
        return ModelsSettings(options=list(self._yaml_config.model_options), roles=roles)

    async def save_models(self, body: ModelsSettingsInput) -> ModelsSettings:
        """Build the new runtime, check the active runs, write the file, swap the runtime.

        No await lies between the check and the swap, so no lock is needed.
        """
        runtime = await self._runtimes.build(self._apply_choices(body.choices))
        active = self._runtimes.current.run_service.active_run_ids()
        if active:
            raise ActiveRuns(active)
        choices = {role: option for role, option in body.choices.items() if option is not None}
        self._store.save_choices(choices)
        self._runtimes.current = runtime
        self._choices = choices
        return self.read_models()

    def _apply_choices(self, choices: Mapping[str, str | None]) -> PipelineConfig:
        """Put each chosen option over the YAML model of its role. Refuse an unknown role or option."""
        models = dict(self._yaml_config.models)
        for role, option in choices.items():
            if role not in self._role_names():
                raise ValueError(f"choices: unknown role '{role}'")
            if option is None:
                continue
            if option not in self._yaml_config.model_options:
                raise ValueError(f"choices.{role}: unknown option '{option}'")
            models[role] = self._yaml_config.model_options[option]
        return self._yaml_config.model_copy(update={"models": models})

    def _role_names(self) -> list[str]:
        """The roles the console shows and a save may configure: translation, then the judge roles."""
        validation = self._yaml_config.validation
        return ["translation"] + list(validation.judge_roles if validation else ())
