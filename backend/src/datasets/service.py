"""Inspect curated datasets and select eligible leaf groups."""

from collections import Counter, defaultdict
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


class DatasetService:
    def __init__(self, store: DatasetStore, checkpoints: Checkpoints, calibration_runs: CalibrationRuns):
        self.store = store
        self._checkpoints = checkpoints
        self._calibration_runs = calibration_runs

    def import_dataset(self, data: bytes, name: str | None = None) -> DatasetSummary:
        with self.store.lock():
            dataset_id, pairs = self.store.import_snapshot(data)
            if name:
                self.store.save_name(dataset_id, name)
            return self._summarize(dataset_id, pairs)

    def rename_dataset(self, dataset_id: str, name: str) -> DatasetSummary:
        with self.store.lock():
            pairs = self.store.load_dataset(dataset_id)
            self.store.save_name(dataset_id, name)
            return self._summarize(dataset_id, pairs)

    def delete_dataset(self, dataset_id: str) -> DeletedDataset:
        """Delete a dataset and its selections when no run or calibration uses them."""
        try:
            with self.store.lock(exclusive=True):
                if not self.store.has_dataset(dataset_id):
                    raise DatasetNotFound("Snapshot or selection not found")
                selection_ids = sorted(self.store.list_selection_ids(dataset_id))
                self._check_references(dataset_id, set(selection_ids))
                self.store.delete(dataset_id, selection_ids)
        except BlockingIOError as error:
            raise DatasetConflict("Datasets are busy. Try again.") from error
        return DeletedDataset(dataset_id=dataset_id, selection_ids=selection_ids)

    def _check_references(self, dataset_id: str, selection_ids: set[str]) -> None:
        """Runs and calibrations are files, so no foreign key blocks the delete."""
        try:
            runs = self._checkpoints.find_referencing_runs(dataset_id, selection_ids)
            calibration_runs = self._calibration_runs.find_referencing_runs(
                selection_ids, self.store.dataset_path(dataset_id)
            )
        except ValueError as error:
            raise DatasetConflict(f"Cannot delete this dataset. {error}") from error
        parts = []
        if runs:
            labels = [f"{run_id} (has batch gate reports)" if has_reports else run_id for run_id, has_reports in runs]
            parts.append(f"Runs use it: {', '.join(labels)}.")
        if calibration_runs:
            parts.append(f"Calibration runs use it: {', '.join(calibration_runs)}.")
        if parts:
            raise DatasetConflict(" ".join(["Cannot delete this dataset.", *parts]))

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
        return self._describe_pairs(self.store.load_page(dataset_id, offset, limit))

    @staticmethod
    def _describe_pairs(pairs: list[CuratedPair]) -> list[DatasetPair]:
        return [
            DatasetPair(**pair.model_dump(include=set(DatasetPair.model_fields)), **pair.labels.model_dump())
            for pair in pairs
        ]

    def select_pairs(self, request: SelectionRequest, *, save: bool) -> SelectionSummary:
        with self.store.lock():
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

    def lock(self, *, exclusive: bool = False):
        """The dataset lock. A run holds it shared while it saves its checkpoint."""
        return self.store.lock(exclusive=exclusive)

    def load_selection_pairs(self, selection_id: str) -> tuple[Selection, list[CuratedPair]]:
        """Load a confirmed selection and its curated pairs, verifying every saved hash."""
        selection = self.store.get_selection(selection_id)
        return selection, load_pairs(selection.source, selection.pair_ids, selection.columns)
