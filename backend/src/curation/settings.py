"""Settings of the Phase 1 curation. The values live in the `curation` section of the pipeline YAML."""

from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Share = Annotated[float, Field(ge=0, le=1)]


class _Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SourceSettings(_Section):
    """The source snapshot. The repository is public, so set this section in a local YAML file only."""

    name: Text
    revision: Text
    kept_block: Text
    excluded_blocks: tuple[Text, ...] = ()


class LabelMaps(_Section):
    """Spellings in the source, mapped to one canonical label."""

    crop: dict[str, str]
    disease: dict[str, str]
    category: dict[str, str]


class DeduplicationSettings(_Section):
    border_max_value: int = Field(ge=0, le=255)
    max_crop_share: Share
    min_crop_side: int = Field(ge=1)
    max_pairs_per_image: int = Field(ge=1)


class ModelSettings(_Section):
    """Image models. A revision or a SHA-256 pins the weights of each model."""

    dino: Text
    dino_revision: Text
    second_encoder: Text
    second_encoder_revision: Text
    sscd_url: Text
    sscd_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    xfeat_revision: Text


class LinkingSettings(_Section):
    dino_k: int = Field(ge=1)
    sscd_k: int = Field(ge=1)
    sscd_size: int = Field(ge=1)
    keypoints: int = Field(ge=8)
    side: int = Field(ge=32)
    group_min_inliers: int = Field(ge=1)
    same_leaf_min_inliers: int = Field(ge=1)
    calibration_images: int = Field(ge=1)
    images_per_shard: int = Field(ge=1)

    @model_validator(mode="after")
    def _keep_a_margin_below_the_leakage_check(self) -> "LinkingSettings":
        if self.group_min_inliers > self.same_leaf_min_inliers:
            raise ValueError("group_min_inliers must not be above same_leaf_min_inliers")
        return self


class LabelCheckSettings(_Section):
    folds: int = Field(ge=2)
    neighbours: int = Field(ge=1)
    reported_neighbours: tuple[int, ...]
    min_groups: int = Field(ge=2)
    probe_epochs: int = Field(ge=1)
    planted_error_share: Share


class QualitySettings(_Section):
    flag_mad: float = Field(gt=0)
    hard_mad: float = Field(gt=0)
    reported_mads: tuple[float, ...]
    visual_clusters: int = Field(ge=1)
    min_side: int = Field(ge=1)
    incomplete_max_pairs: int = Field(ge=0)


class SplitSettings(_Section):
    min_groups: int = Field(ge=1)


class SelectionSettings(_Section):
    redundant_min_inliers: int = Field(ge=1)
    typical_percentile: Share
    class_loss_warning: Share


class CheckSettings(_Section):
    leakage_ceiling: Share
    leakage_sample: int = Field(ge=1)
    leakage_k: int = Field(ge=1)
    question_mix_max_shift: float = Field(ge=0)


class RuntimeSettings(_Section):
    """Speed and storage only. These values do not change the result."""

    workers: int | None = Field(default=None, ge=1)
    batch_size: int = Field(ge=1)
    match_batch_size: int = Field(ge=1)
    query_batch_size: int = Field(ge=1)
    cached_images: int = Field(ge=1)
    release_dir: Path | None = None
    checkpoint_dir: Path | None = None
    prior_scores_dir: Path | None = None


class SampleSettings(_Section):
    """A trial run on a few classes. Zero classes means the full source."""

    classes: int = Field(default=0, ge=0)
    images_per_class: int = Field(default=60, ge=1)


class CurationSettings(_Section):
    version: Text
    seed: int
    work_dir: Path
    source: SourceSettings | None = None
    sample: SampleSettings = SampleSettings()
    label_maps: LabelMaps
    deduplication: DeduplicationSettings
    models: ModelSettings
    linking: LinkingSettings
    label_check: LabelCheckSettings
    quality: QualitySettings
    split: SplitSettings
    selection: SelectionSettings
    checks: CheckSettings
    runtime: RuntimeSettings

    def resolve_paths(self, directory: Path) -> "CurationSettings":
        """Return a copy whose paths start from `directory`."""
        folders = {
            name: directory / value
            for name in ("release_dir", "checkpoint_dir", "prior_scores_dir")
            if (value := getattr(self.runtime, name)) is not None
        }
        return self.model_copy(
            update={"work_dir": directory / self.work_dir, "runtime": self.runtime.model_copy(update=folders)}
        )
