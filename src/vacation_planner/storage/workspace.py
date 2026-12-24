"""Atomic JSON checkpoint workspace manager for trips/<trip_id>/."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, TypeAdapter

T = TypeVar("T", bound=BaseModel)


class TripWorkspace:
    """Manages reading/writing human-readable JSON stage files for a single trip."""

    STAGE_RAW_INTENT = "00_raw_intent.md"
    STAGE_CURATED_INTENT_MD = "00_curated_intent.md"
    STAGE_CURATED_INTENT_JSON = "00_curated_intent.json"
    STAGE_INTENT = "01_intent.json"
    STAGE_CORRIDORS = "02_corridors_and_pois.json"
    STAGE_EVALUATED_POIS = "03_evaluated_pois.json"
    STAGE_SCORED_PATHS = "04_scored_paths.json"
    STAGE_FEASIBLE_PATHS = "05_feasible_paths.json"
    STAGE_PHASE1_ADVICE = "05_phase1_advice.json"

    def __init__(self, trips_root: Path, trip_id: str) -> None:
        self.trips_root = Path(trips_root)
        self.trip_id = trip_id
        self.trip_dir = self.trips_root / trip_id
        self.exports_dir = self.trip_dir / "exports"

    def ensure_dirs(self) -> None:
        self.trip_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, filename: str) -> Path:
        return self.trip_dir / filename

    def exists(self, filename: str) -> bool:
        return self.path_for(filename).exists()

    def write_text(self, filename: str, content: str) -> Path:
        self.ensure_dirs()
        target = self.path_for(filename)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
        return target

    def read_text(self, filename: str) -> str:
        return self.path_for(filename).read_text(encoding="utf-8")

    def save_model(self, filename: str, model: BaseModel) -> Path:
        return self.write_text(filename, model.model_dump_json(indent=2))

    def load_model(self, filename: str, schema: type[T]) -> T:
        raw = self.read_text(filename)
        return schema.model_validate_json(raw)

    def save_list(self, filename: str, items: list[BaseModel]) -> Path:
        payload = [item.model_dump(mode="json") for item in items]
        return self.write_text(filename, json.dumps(payload, indent=2))

    def load_list(self, filename: str, item_schema: type[T]) -> list[T]:
        raw = self.read_text(filename)
        adapter = TypeAdapter(list[item_schema])  # type: ignore[valid-type]
        return adapter.validate_json(raw)
