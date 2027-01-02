"""Inspect curated datasets and select eligible leaf groups."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import zip_longest
from random import Random

from src.calibration.calibration_runs import CalibrationRuns
from src.datasets.schema import (
    DatasetPair,
    DatasetSummary,
    DeletedDataset,
    PreviewPair,
    SampleCount,
    SelectionRequest,
    SelectionSummary,
)
from src.datasets.store import DatasetConflict, DatasetNotFound, DatasetStore, Selection
from src.ingestion.curated_pair import CuratedPair, load_pairs
from src.runs.checkpoints import Checkpoints


@dataclass(frozen=True)
class CleanupResult:
    """The removed dataset IDs, and the kept IDs with the reason for each."""

    removed: list[str]
    kept: dict[str, str]


class DatasetService:
    def __init__(self, store: DatasetStore, checkpoints: Checkpoints, calibration_runs: CalibrationRuns):
        self.store = store
        self._checkpoints = checkpoints
        self._calibration_runs = calibration_runs

    def import_dataset(self, data: bytes, name: str | None = None) -> DatasetSummary:
        with self.store.lock():
            dataset_id, pairs = self.store.import_snapshot(data)
            # The same bytes bring a deleted dataset and its name back.
            self.store.clear_deleted(dataset_id)
            if name:
                self.store.save_name(dataset_id, name)
            return self._summarize(dataset_id, pairs)

    def rename_dataset(self, dataset_id: str, name: str) -> DatasetSummary:
        with self.store.lock():
            if not self.store.has_dataset(dataset_id):
                raise DatasetNotFound("Snapshot or selection not found")
            pairs = self.store.load_dataset(dataset_id)
            self.store.save_name(dataset_id, name)
            return self._summarize(dataset_id, pairs)

    def delete_dataset(self, dataset_id: str) -> DeletedDataset:
        """Hide a dataset. Its files stay on disk for the runs that use them."""
        try:
            with self.store.lock(exclusive=True):
                if not self.store.has_dataset(dataset_id):
                    raise DatasetNotFound("Snapshot or selection not found")
                selection_ids = sorted(self.store.list_selection_ids(dataset_id))
                self.store.mark_deleted(dataset_id)
        except BlockingIOError as error:
            raise DatasetConflict("Datasets are busy. Try again.") from error
        return DeletedDataset(dataset_id=dataset_id, selection_ids=selection_ids)

    def require_active(self, dataset_id: str) -> None:
        """Refuse new work on a deleted dataset. The runs that use it keep working."""
        if self.store.is_deleted(dataset_id):
            raise DatasetConflict(f"The dataset {dataset_id} was deleted.")

    def remove_unused(self) -> CleanupResult:
        """Remove the files of each deleted dataset that no run references. Keep the others with a reason."""
        removed: list[str] = []
        kept: dict[str, str] = {}
        try:
            with self.store.lock(exclusive=True):
                dataset_ids = self.store.list_deleted_ids()
                try:
                    references = self._find_references(dataset_ids)
                except ValueError as error:
                    # An unreadable record can reference any dataset, so keep them all.
                    kept = {dataset_id: str(error) for dataset_id in dataset_ids}
                    return CleanupResult(removed=removed, kept=kept)
                for dataset_id in dataset_ids:
                    if dataset_id in references:
                        kept[dataset_id] = f"Runs use it: {', '.join(references[dataset_id])}."
                        continue
                    # The marker goes last, so a crash leaves the dataset hidden and a rerun finishes it.
                    self.store.delete(dataset_id, sorted(self.store.list_selection_ids(dataset_id)))
                    self.store.clear_deleted(dataset_id)
                    removed.append(dataset_id)
        except BlockingIOError as error:
            raise DatasetConflict("Datasets are busy. Try again.") from error
        return CleanupResult(removed=removed, kept=kept)

    def _find_references(self, dataset_ids: list[str]) -> dict[str, list[str]]:
        """Map each dataset to the names of the runs that reference it. An unreadable record raises ValueError."""
        references = {}
        for dataset_id in dataset_ids:
            selection_ids = set(self.store.list_selection_ids(dataset_id))
            runs = [run_id for run_id, _ in self._checkpoints.find_referencing_runs(dataset_id, selection_ids)]
            runs.extend(
                self._calibration_runs.find_referencing_runs(selection_ids, self.store.dataset_path(dataset_id))
            )
            if runs:
                references[dataset_id] = runs
        return references

    def _summarize(self, dataset_id: str, pairs: list[CuratedPair]) -> DatasetSummary:
        eligible = [pair for pair in pairs if pair.split != "held"]
        samples = Counter((pair.labels.crop, pair.labels.disease, pair.question_type, pair.split) for pair in pairs)
        return DatasetSummary(
            dataset_id=dataset_id,
            name=self.store.load_name(dataset_id),
            total_pairs=len(pairs),
            eligible_pairs=len(eligible),
            images=len({pair.image_id for pair in pairs}),
            groups=len({pair.group_id for pair in pairs}),
            splits=Counter(pair.split for pair in pairs),
            crops=sorted({pair.labels.crop for pair in eligible}),
            question_types=sorted({pair.question_type for pair in eligible}),
            sample_pairs=self._describe_pairs(pairs[:3]),
            distribution=[
                SampleCount(crop=crop, disease=disease, question_type=question_type, split=split, pairs=count)
                for (crop, disease, question_type, split), count in sorted(samples.items())
            ],
        )

    def list_datasets(self) -> list[DatasetSummary]:
        summaries = []
        for key in self.store.list_ids():
            try:
                summaries.append(self._summarize(key, self.store.load_dataset(key)))
            except (FileNotFoundError, DatasetNotFound):
                # A concurrent delete removed the snapshot after the directory scan.
                continue
        return summaries

    def list_pairs(self, dataset_id: str, offset: int, limit: int) -> list[DatasetPair]:
        if not self.store.has_dataset(dataset_id):
            raise DatasetNotFound("Snapshot or selection not found")
        return self._describe_pairs(self.store.load_page(dataset_id, offset, limit))

    @staticmethod
    def _describe_pairs(pairs: list[CuratedPair]) -> list[DatasetPair]:
        return [
            DatasetPair(**pair.model_dump(include=set(DatasetPair.model_fields)), **pair.labels.model_dump())
            for pair in pairs
        ]

    def select_pairs(self, request: SelectionRequest, *, save: bool) -> SelectionSummary:
        with self.store.lock():
            self.require_active(request.dataset_id)
            groups = defaultdict(list)
            for pair in self.store.load_dataset(request.dataset_id):
                if pair.split == "held" or (request.splits and pair.split not in request.splits):
                    continue
                if request.crops and pair.labels.crop not in request.crops:
                    continue
                if request.question_types and pair.question_type not in request.question_types:
                    continue
                groups[pair.group_id].append(pair)
            if not groups:
                raise ValueError("No eligible pairs match the filters")
            selected = []
            for group in self._order_groups(list(groups.values()), request):
                selected.extend(group)
                if request.method != "all" and len(selected) >= request.sample_size:
                    break
            selection_id = self.store.identify_selection(request, [pair.pair_id for pair in selected], save=save)
            return SelectionSummary(
                selection_id=selection_id,
                dataset_id=request.dataset_id,
                eligible_pairs=sum(map(len, groups.values())),
                selected_pairs=len(selected),
                groups=len({pair.group_id for pair in selected}),
                preview=[PreviewPair.model_validate(pair, from_attributes=True) for pair in selected[:10]],
            )

    @staticmethod
    def _order_groups(groups: list[list[CuratedPair]], request: SelectionRequest) -> list[list[CuratedPair]]:
        if request.method == "all":
            return groups
        random = Random(request.seed)
        random.shuffle(groups)
        if request.method == "random":
            return groups
        # Rotate across split and crop strata without dividing a leaf group.
        strata = defaultdict(list)
        for group in groups:
            strata[group[0].split, group[0].labels.crop].append(group)
        return [group for batch in zip_longest(*strata.values()) for group in batch if group]

    def get_selection(self, selection_id: str) -> Selection:
        return self.store.get_selection(selection_id)

    def lock(self):
        """The dataset lock. A run holds it shared while it saves its checkpoint."""
        return self.store.lock()

    def load_selection_pairs(self, selection_id: str) -> tuple[Selection, list[CuratedPair]]:
        """Load a confirmed selection and its curated pairs, verifying every saved hash."""
        selection = self.store.get_selection(selection_id)
        return selection, load_pairs(selection.source, selection.pair_ids, selection.columns)
