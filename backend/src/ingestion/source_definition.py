"""Declares a source: its fields, their rules, and how they are read from YAML and written to JSON."""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import TypeAdapter, with_config

from src.ingestion.bronze_store import RECORD_FIELDS

# The key becomes a directory path in Bronze, so neither part may be able to leave it.
_SNAPSHOT_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*")


@with_config(extra="forbid")
@dataclass(frozen=True, slots=True)
class RecordTable:
    """One CSV or Parquet table, with the published split it holds."""

    path: Path
    source_split: str | None = None


@with_config(extra="forbid")
@dataclass(frozen=True, slots=True)
class SourceDefinition:
    """One revision of a source.

    Attributes:
        name: Name of the source.
        revision: Version of the source, such as a commit or a capture date.
        license: Licence and rights basis of the source.
        root: Folder that holds the files.
        tables: Record tables, with paths relative to `root`.
        columns: Column name in the tables, keyed by `RawRecord` field.
        required_values: `RawRecord` fields that must not be blank.
        images: Patterns relative to `root` that match zip files or images.
        image_source: Key of the stored snapshot that holds the images, instead of `images`.
        train_only: Whether the records may only enter the train split.
        qa_only: Whether the source contains only QA records without images or `image_source`.
    """

    name: str
    revision: str
    license: str
    root: Path
    tables: tuple[RecordTable, ...]
    columns: dict[str, str]
    required_values: tuple[str, ...] = ()
    images: tuple[str, ...] = ()
    image_source: str | None = None
    train_only: bool = False
    qa_only: bool = False

    def __post_init__(self) -> None:
        if invalid := [key for key in (self.key, self.image_source) if key and not _SNAPSHOT_KEY.fullmatch(key)]:
            raise ValueError(f"{invalid[0]!r} is not a valid <name>/<revision>")
        if not self.tables:
            raise ValueError("tables must not be empty")
        if self.qa_only:
            if self.images or self.image_source:
                raise ValueError("qa_only source must not set images or image_source")
            if missing := [field for field in ("question_text", "answer") if field not in self.columns]:
                raise ValueError(f"qa_only source must map question_text and answer; missing: {', '.join(missing)}")
        elif bool(self.images) == bool(self.image_source):
            raise ValueError("give exactly one of images and image_source")
        if unknown := {*self.columns, *self.required_values} - set(RECORD_FIELDS):
            raise ValueError(f"unknown record fields: {sorted(unknown)}")

    @property
    def key(self) -> str:
        """Key of the snapshot in Bronze, `<name>/<revision>`."""
        return f"{self.name}/{self.revision}"


_ADAPTER = TypeAdapter(SourceDefinition)


def load_source_definition(path: Path) -> SourceDefinition:
    """Loads and validates a source definition.

    Args:
        path: YAML file with the fields of `SourceDefinition`.

    Returns:
        The validated definition.

    Raises:
        ValueError: The file has an unknown field or an invalid value; the message names its location.
    """
    return _ADAPTER.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))


def dump_source_definition(definition: SourceDefinition) -> dict[str, object]:
    """Converts a definition to JSON values, without `root` because moving the files changes nothing."""
    dumped = _ADAPTER.dump_python(definition, mode="json", exclude={"root"})
    if not definition.qa_only:
        dumped.pop("qa_only", None)
    return dumped
