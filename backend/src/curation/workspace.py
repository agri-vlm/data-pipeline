"""Files of one curation run, and the small helpers that every step shares."""

import json
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src.curation.settings import CurationSettings, SourceSettings
from src.file_write import write_text_atomically

SPLITS = ("train", "val", "test")


class CurationError(Exception):
    """A curation step cannot continue. The message tells the operator why."""


@dataclass(frozen=True)
class Workspace:
    """Resolve the paths of a run and read or write its reports.

    Layout: `raw/data/<split>.parquet` and `raw/images/` hold the source, `out/` holds the
    output of each step, and the release folder holds the curated dataset.
    """

    settings: CurationSettings

    @property
    def raw_data_dir(self) -> Path:
        return self.settings.work_dir / "raw" / "data"

    @property
    def image_dir(self) -> Path:
        return self.settings.work_dir / "raw" / "images"

    @property
    def model_dir(self) -> Path:
        return self.settings.work_dir / "models"

    @property
    def release_dir(self) -> Path:
        return self.settings.runtime.release_dir or self.settings.work_dir / "release"

    @property
    def checkpoint_dir(self) -> Path:
        return self.settings.runtime.checkpoint_dir or self.settings.work_dir / "out" / "same_leaf_shards"

    @property
    def workers(self) -> int:
        return self.settings.runtime.workers or os.cpu_count() or 2

    @property
    def source(self) -> SourceSettings:
        if self.settings.source is None:
            raise CurationError("Set curation.source in a local pipeline YAML file")
        return self.settings.source

    def out(self, name: str) -> Path:
        """Return the path of a step output and create its folder."""
        directory = self.settings.work_dir / "out"
        directory.mkdir(parents=True, exist_ok=True)
        return directory / name

    def write_report(self, report: dict[str, Any], name: str) -> None:
        write_json(self.out(name), report)

    def write_ledger(self, frames: Iterable[pd.DataFrame], step: int) -> pd.DataFrame:
        """Save every item that a step dropped or moved."""
        filled = [frame for frame in frames if len(frame)]
        ledger = pd.concat(filled, ignore_index=True) if filled else build_ledger("qa", [], step, "", "")
        ledger["run_id"] = self.settings.version
        ledger.to_parquet(self.out(f"ledger_s{step}.parquet"), index=False)
        return ledger


def build_ledger(
    entity: str,
    ids: Iterable[str],
    step: int,
    tier: str,
    reason: str | Iterable[str],
    action: str = "drop",
    merged_into: Sequence[str] | None = None,
) -> pd.DataFrame:
    """Build one row for each image or QA pair that a step dropped (`drop`) or gave to another image (`move`)."""
    ids = list(ids)
    count = len(ids)
    return pd.DataFrame(
        {
            "entity": [entity] * count,
            "id": ids,
            "step": [step] * count,
            "tier": [tier] * count,
            "reason": [reason] * count if isinstance(reason, str) else [str(value) for value in reason],
            "action": [action] * count,
            "merged_into": list(merged_into) if merged_into is not None else [None] * count,
            "score": [np.nan] * count,
        }
    )


def build_class_id(crop: pd.Series, disease: pd.Series) -> pd.Series:
    return crop.astype(str) + "|" + disease.astype(str)


def measure_balance(counts: pd.Series) -> dict[str, float]:
    """Describe how evenly the QA pairs spread over the classes."""
    ordered = counts[counts > 0].sort_values(ascending=False).astype(float)
    shares = ordered / ordered.sum()
    return {
        "n_classes": len(ordered),
        "top1_share": round(float(shares.iloc[0]), 4),
        "top10_share": round(float(shares.iloc[:10].sum()), 4),
        "max_over_median": round(float(ordered.iloc[0] / ordered.median()), 2),
        "effective_classes": round(float(np.exp(-(shares * np.log(shares)).sum())), 1),
    }


def write_json(path: Path, content: dict[str, Any]) -> None:
    write_text_atomically(path, json.dumps(content, indent=2, ensure_ascii=False, default=_to_plain_value) + "\n")


def _to_plain_value(value: Any) -> Any:
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    return str(value)
