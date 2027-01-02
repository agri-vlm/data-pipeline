"""Publish complete immutable snapshots and confirmed pair lists."""

import json
from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

import duckdb
from pydantic import BaseModel

from src.datasets.schema import SelectionRequest
from src.file_lock import hold_lock
from src.identifiers import SHA256_HEX, sha256_file
from src.ingestion.curated_pair import CuratedColumns, CuratedPair, list_pair_ids, load_pairs


class DatasetNotFound(ValueError):
    """The dataset or selection identifier is malformed or absent on disk."""


class DatasetConflict(Exception):
    """The dataset changed on disk or another process holds its lock."""


class Selection(BaseModel):
    criteria: SelectionRequest
    columns: CuratedColumns
    pair_ids: list[str]
    source: Path

    @property
    def dataset_id(self) -> str:
        return self.criteria.dataset_id


class DatasetStore:
    def __init__(self, root: Path, columns: CuratedColumns):
        self.root = root
        self.columns = columns

    def lock(self, *, exclusive: bool = False):
        """Coordinate dataset writers through one lock file beside the snapshots."""
        return hold_lock(self.root / ".lock", exclusive=exclusive)

    def has_dataset(self, dataset_id: str) -> bool:
        """An active dataset has its snapshot on disk and no delete marker."""
        return (
            bool(SHA256_HEX.fullmatch(dataset_id))
            and (self.root / f"{dataset_id}.parquet").is_file()
            and not self.is_deleted(dataset_id)
        )

    def dataset_path(self, dataset_id: str) -> Path:
        if not SHA256_HEX.fullmatch(dataset_id):
            raise DatasetNotFound("Invalid identifier")
        return self.root / f"{dataset_id}.parquet"

    # A marker file hides a deleted dataset. Its files stay on disk for the runs that use them.
    def is_deleted(self, dataset_id: str) -> bool:
        return self._marker_path(dataset_id).is_file()

    def mark_deleted(self, dataset_id: str) -> None:
        self._marker_path(dataset_id).touch()

    def clear_deleted(self, dataset_id: str) -> None:
        self._marker_path(dataset_id).unlink(missing_ok=True)

    def list_deleted_ids(self) -> list[str]:
        return sorted(path.stem for path in self.root.glob("*.deleted") if SHA256_HEX.fullmatch(path.stem))

    def _marker_path(self, dataset_id: str) -> Path:
        return self.root / f"{dataset_id}.deleted"

    def import_snapshot(self, data: bytes) -> tuple[str, list[CuratedPair]]:
        dataset_id = sha256(data).hexdigest()
        self.root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.root, suffix=".tmp") as temporary:
            temporary.write(data)
            temporary.flush()
            source = Path(temporary.name)
            pairs = self._read_pairs(source)
            self._validate_pairs(pairs)
            self._publish(source, self.root / f"{dataset_id}.parquet")
        return dataset_id, pairs

    def _read_pairs(self, source: Path) -> list[CuratedPair]:
        try:
            identifiers = list_pair_ids(source, self.columns)
            if not identifiers:
                raise ValueError("The file has no pairs")
            if len(set(identifiers)) != len(identifiers):
                raise ValueError("The file has duplicate pair IDs")
            return load_pairs(source, identifiers, self.columns)
        except duckdb.Error as error:
            raise ValueError("The file is not a readable Parquet file") from error

    @staticmethod
    def _validate_pairs(pairs: list[CuratedPair]) -> None:
        splits = {}
        images = {}
        for pair in pairs:
            if splits.setdefault(pair.group_id, pair.split) != pair.split:
                raise ValueError("A group spans multiple splits")
            identity = (pair.group_id, pair.image_reference, pair.labels)
            if images.setdefault(pair.image_id, identity) != identity:
                raise ValueError("Inconsistent group, reference or labels for an image")

    @staticmethod
    def _publish(source: Path, destination: Path) -> None:
        # A concurrent upload of the same content can win the race.
        with suppress(FileExistsError):
            destination.hardlink_to(source)

    # The name is a label outside the snapshot. A new import of the same content can change it.
    def save_name(self, dataset_id: str, name: str) -> None:
        with NamedTemporaryFile("w", dir=self.root, encoding="utf-8", suffix=".tmp", delete=False) as temporary:
            temporary.write(name)
        Path(temporary.name).replace(self.root / f"{dataset_id}.name")

    def load_name(self, dataset_id: str) -> str | None:
        try:
            return (self.root / f"{dataset_id}.name").read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def list_ids(self) -> list[str]:
        return sorted(
            path.stem
            for path in self.root.glob("*.parquet")
            if SHA256_HEX.fullmatch(path.stem) and not self.is_deleted(path.stem)
        )

    def list_selection_ids(self, dataset_id: str) -> list[str]:
        """Return the saved selections that belong to this dataset, tolerating corrupt files."""
        selection_ids = []
        for path in self.root.glob("*.json"):
            if not SHA256_HEX.fullmatch(path.stem):
                continue
            try:
                data = json.loads(path.read_bytes())
            except (OSError, ValueError):
                continue
            if data.get("criteria", {}).get("dataset_id") == dataset_id:
                selection_ids.append(path.stem)
        return selection_ids

    def delete(self, dataset_id: str, selection_ids: list[str]) -> None:
        """Remove selections, the name label, then the snapshot last so a retry stays possible."""
        for selection_id in selection_ids:
            (self.root / f"{selection_id}.json").unlink(missing_ok=True)
        (self.root / f"{dataset_id}.name").unlink(missing_ok=True)
        (self.root / f"{dataset_id}.parquet").unlink(missing_ok=True)

    def load_dataset(self, dataset_id: str) -> list[CuratedPair]:
        return self._read_pairs(self._resolve_file(dataset_id, ".parquet"))

    def load_page(self, dataset_id: str, offset: int, limit: int) -> list[CuratedPair]:
        """Read only the pairs of one page, because a source can have many pairs."""
        source = self._resolve_file(dataset_id, ".parquet")
        return load_pairs(source, list_pair_ids(source, self.columns)[offset : offset + limit], self.columns)

    def _resolve_file(self, identifier: str, suffix: str) -> Path:
        if not SHA256_HEX.fullmatch(identifier):
            raise DatasetNotFound("Invalid identifier")
        path = self.root / f"{identifier}{suffix}"
        if path.is_symlink() or not path.is_file():
            raise DatasetNotFound("Snapshot or selection not found")
        if sha256_file(path) != identifier:
            raise DatasetConflict("Snapshot or selection changed on disk")
        return path

    def identify_selection(self, criteria: SelectionRequest, pair_ids: list[str], *, save: bool) -> str:
        selection = Selection(
            criteria=criteria,
            columns=self.columns,
            pair_ids=pair_ids,
            source=self.root / f"{criteria.dataset_id}.parquet",
        )
        data = selection.model_dump_json(exclude={"source"}).encode()
        selection_id = sha256(data).hexdigest()
        if save:
            with NamedTemporaryFile(dir=self.root) as temporary:
                temporary.write(data)
                temporary.flush()
                self._publish(Path(temporary.name), self.root / f"{selection_id}.json")
        return selection_id

    def get_selection(self, selection_id: str) -> Selection:
        data = json.loads(self._resolve_file(selection_id, ".json").read_bytes())
        source = self._resolve_file(data["criteria"]["dataset_id"], ".parquet")
        selection = Selection(**data, source=source)
        if selection.columns != self.columns:
            raise ValueError("The curated column mapping changed. Confirm a new selection.")
        return selection
