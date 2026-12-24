"""Configuration loader combining config/models.yaml and environment variables (.env)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMSettings(BaseModel):
    """3-tier OpenRouter model routing & budget settings."""

    paid_model: str | None = None
    max_budget_usd: float = Field(default=0.0, ge=0.0)
    primary_free_model: str = "meta-llama/llama-3.3-70b-instruct:free"
    enable_dynamic_free_fallback: bool = True
    dynamic_free_min_context: int = 16384
    dynamic_free_preferred_families: list[str] = Field(
        default_factory=lambda: ["llama", "qwen", "deepseek", "gemini", "mistral", "gemma"]
    )
    cooldown_seconds: int = Field(default=300, ge=10)
    max_rpm: int = Field(default=12, ge=1)
    timeout_seconds: int = Field(default=120, ge=5)
    max_output_tokens: int = Field(default=8192, ge=512)
    reasoning_effort: str | None = "medium"
    max_repair_attempts: int = Field(default=1, ge=0, le=3)


class Phase1Settings(BaseModel):
    """Phase 1 corridor, POI, weather, and pruning knobs."""

    max_candidate_paths: int = Field(default=12, ge=1, le=25)
    max_poi_overlap: float = Field(default=0.75, gt=0.0, le=1.0)
    top_k_paths: int = Field(default=3, ge=1)
    corridor_buffer_miles: float = Field(default=150.0, gt=0.0)
    poi_search_radius_miles: float = Field(default=25.0, gt=0.0)
    max_poi_to_hotel_drive_minutes: float = Field(default=90.0, gt=5.0, le=240.0)
    max_pois_per_corridor: int = Field(default=35, ge=5)
    poi_eval_batch_size: int = Field(default=12, ge=1, le=25)
    weather_years: int = Field(default=5, ge=1, le=15)


class AppSettings(BaseSettings):
    """Runtime settings loaded from .env and overlaid with config/models.yaml."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    geoapify_api_key: str = ""
    osrm_base_url: str = "https://router.project-osrm.org"
    nps_api_key: str = ""

    project_root: Path = Field(default_factory=lambda: Path.cwd())
    config_file: Path = Field(default_factory=lambda: Path("config/models.yaml"))
    trips_dir: Path = Field(default_factory=lambda: Path("trips"))
    cache_db_path: Path = Field(default_factory=lambda: Path("cache/planner.db"))

    llm: LLMSettings = Field(default_factory=LLMSettings)
    phase1: Phase1Settings = Field(default_factory=Phase1Settings)


def load_settings(
    config_path: Path | None = None,
    project_root: Path | None = None,
) -> AppSettings:
    """Load AppSettings from environment/.env and merge YAML overrides."""
    root = project_root or Path.cwd()
    cfg_file = config_path or (root / "config" / "models.yaml")

    yaml_data: dict[str, Any] = {}
    if cfg_file.exists():
        with cfg_file.open("r", encoding="utf-8") as f:
            loaded = yaml.safe_load(f) or {}
            if isinstance(loaded, dict):
                yaml_data = loaded

    kwargs: dict[str, Any] = {
        "project_root": root,
        "config_file": cfg_file,
        "trips_dir": root / "trips",
        "cache_db_path": root / "cache" / "planner.db",
    }
    if "llm" in yaml_data and isinstance(yaml_data["llm"], dict):
        kwargs["llm"] = LLMSettings.model_validate(yaml_data["llm"])
    if "phase1" in yaml_data and isinstance(yaml_data["phase1"], dict):
        kwargs["phase1"] = Phase1Settings.model_validate(yaml_data["phase1"])

    return AppSettings(**kwargs)
