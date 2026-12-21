"""Historical weather statistics and POI weather suitability models."""

from __future__ import annotations

from pydantic import BaseModel, Field


class WeatherWindowStats(BaseModel):
    """Historical weather summary for one sub-window (e.g., early_aug)."""

    window_label: str
    years_sampled: int = Field(default=5, ge=1)
    avg_high_f: float
    avg_low_f: float
    pct_rainy_days: float = Field(ge=0.0, le=1.0)
    pct_extreme_heat_days: float = Field(ge=0.0, le=1.0)
    pct_thunderstorm_days: float = Field(ge=0.0, le=1.0)
    suitability_score: float = Field(ge=0.4, le=1.0)
    advisory: str = ""


class POIWeatherProfile(BaseModel):
    """Per-POI historical weather profile across all candidate sub-windows."""

    cluster_key: str
    windows: dict[str, WeatherWindowStats] = Field(default_factory=dict)
    best_window_label: str | None = None
