"""Request and response models for the model settings API."""

from pydantic import BaseModel, ConfigDict


class RoleChoice(BaseModel):
    """One role and the option it uses. A null choice means the role uses its YAML model."""

    role: str
    choice: str | None
    yaml_model: str | None


class ModelsSettings(BaseModel):
    """The option names and the roles, the same shape for GET and for a save response."""

    options: list[str]
    roles: list[RoleChoice]


class ModelsSettingsInput(BaseModel):
    """A whole save of the choices. It replaces every saved choice; a missing role is the same as null."""

    model_config = ConfigDict(extra="forbid")

    choices: dict[str, str | None]
